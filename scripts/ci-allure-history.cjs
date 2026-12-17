// Shared by the workflow and regression tests. No branch filter: CI history
// belongs to this repository's test workflow, including changes of lab branch.
const fs = require('node:fs/promises');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const MAX_SOURCES = 20;

async function findHistorySources({ github, context }) {
  const { owner, repo } = context.repo;
  const repository = `${owner}/${repo}`;
  const runs = await github.paginate(github.rest.actions.listWorkflowRuns, {
    owner, repo, workflow_id: 'lab2-tests.yml', status: 'completed', per_page: 100,
  });
  const candidates = runs
    .filter(run => run.id !== context.runId && run.run_number < context.runNumber
      && run.head_repository?.full_name === repository)
    .sort((a, b) => b.run_number - a.run_number);
  const sources = [];
  for (const run of candidates) {
    const artifacts = await github.paginate(github.rest.actions.listWorkflowRunArtifacts, {
      owner, repo, run_id: run.id, per_page: 100,
    });
    const available = artifacts.filter(artifact => !artifact.expired);
    // The old artifacts can contain local runs as well. The merger selects
    // only this CI run by its timestamps, as the previous recovery script did.
    const preferred = ['allure-history-ci', 'allure-history'];
    const artifact = preferred.flatMap(name => available
      .filter(item => item.name === name).sort((a, b) => b.id - a.id))[0];
    if (!artifact) continue;
    sources.push({
      run_id: run.id, run_number: run.run_number, branch: run.head_branch,
      created_at: run.created_at, updated_at: run.updated_at, url: run.html_url,
      artifact_id: artifact.id, artifact_name: artifact.name,
    });
    if (sources.length === MAX_SOURCES) break;
  }
  return sources;
}

async function archiveBytes(response) {
  if (Buffer.isBuffer(response.data) || response.data instanceof ArrayBuffer
      || ArrayBuffer.isView(response.data)) return Buffer.from(response.data);
  const location = response.headers?.location || response.data?.url;
  if (!location) throw new Error('Artifact API returned no archive');
  const download = await fetch(location, { signal: AbortSignal.timeout(60000) });
  if (!download.ok) throw new Error('Artifact download failed');
  return Buffer.from(await download.arrayBuffer());
}

async function restoreHistory({ github, context, core, sources }) {
  const root = process.env.GITHUB_WORKSPACE || process.cwd();
  const temporary = await fs.mkdtemp(path.join(process.env.RUNNER_TEMP || require('node:os').tmpdir(), 'allure-ci-'));
  try {
    const manifest = [];
    for (const source of sources) {
      const archive = path.join(temporary, `${source.run_id}.zip`);
      try {
        const response = await github.rest.actions.downloadArtifact({
          ...context.repo, artifact_id: source.artifact_id, archive_format: 'zip',
        });
        await fs.writeFile(archive, await archiveBytes(response));
      } catch {
        // Never log a signed artifact URL or an authorization header.
        throw new Error(`Could not download Allure history from CI #${source.run_number}`);
      }
      manifest.push({ ...source, archive });
      core.info(`Restoring CI #${source.run_number} (${source.branch})`);
    }
    const manifestPath = path.join(temporary, 'sources.json');
    await fs.writeFile(manifestPath, JSON.stringify(manifest));
    const output = execFileSync('python3', [
      path.join(root, 'scripts/merge-ci-allure-history.py'), manifestPath,
      path.join(root, 'allure-history-v2'),
    ], { encoding: 'utf8' });
    core.info(output.trim());
    const repositoryURL = `${context.serverUrl || 'https://github.com'}/${context.repo.owner}/${context.repo.repo}`;
    const runURL = `${repositoryURL}/actions/runs/${context.runId}`;
    await fs.mkdir(path.join(root, 'allure-results'), { recursive: true });
    await fs.writeFile(path.join(root, 'allure-results/executor.json'), JSON.stringify({
      name: 'GitHub Actions', type: 'github', url: repositoryURL,
      buildOrder: context.runNumber, buildName: `CI #${context.runNumber}`,
      buildUrl: runURL, reportUrl: runURL, reportName: `CI #${context.runNumber}`,
    }));
  } finally {
    await fs.rm(temporary, { recursive: true, force: true });
  }
}

module.exports = { findHistorySources, restoreHistory };
