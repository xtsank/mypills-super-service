const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.resolve(__dirname, '../..');

// Exercise the actual github-script entry point, including its API filters.
async function selectSources({ runId, runNumber, runs }) {
  const workflow = fs.readFileSync(path.join(root, '.github/workflows/lab2-tests.yml'), 'utf8');
  const block = workflow.split('id: previous_history')[1].split('script: |\n')[1].split('\n      - name:')[0];
  const script = block.split('\n').map(line => line.replace(/^            /, '')).join('\n');
  const outputs = {};
  const artifacts = id => [{ id: id + 1, name: 'allure-history-ci', expired: false }];
  const github = {
    rest: { actions: {
      listWorkflowRuns: async ({ branch }) => ({ data: { workflow_runs: runs.filter(run => !branch || run.head_branch === branch) } }),
      listWorkflowRunArtifacts: async ({ run_id }) => ({ data: { artifacts: artifacts(run_id) } }),
    } },
    paginate: async (method, options) => {
      if (method === github.rest.actions.listWorkflowRuns) return (await method(options)).data.workflow_runs;
      if (method === github.rest.actions.listWorkflowRunArtifacts) return (await method(options)).data.artifacts;
      throw new Error('Unexpected GitHub endpoint');
    },
  };
  const context = { repo: { owner: 'xtsank', repo: 'mypills-super-service' },
    runId, runNumber, ref: 'refs/heads/lab5-testing', payload: {} };
  const core = { setOutput: (name, value) => outputs[name] = value, info() {} };
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const saved = process.env.GITHUB_WORKSPACE;
  process.env.GITHUB_WORKSPACE = root;
  try { await new AsyncFunction('github', 'context', 'core', 'require', script)(github, context, core, require); }
  finally { if (saved === undefined) delete process.env.GITHUB_WORKSPACE; else process.env.GITHUB_WORKSPACE = saved; }
  return outputs.sources ? JSON.parse(outputs.sources) : outputs.run_id ? [{ run_id: Number(outputs.run_id) }] : [];
}

function run(id, number, branch, repository = 'xtsank/mypills-super-service') {
  return { id, run_number: number, head_branch: branch,
    head_repository: { full_name: repository },
    created_at: '2026-12-17T14:00:00Z', updated_at: '2026-12-17T14:10:00Z',
    html_url: `https://github.com/xtsank/mypills-super-service/actions/runs/${id}` };
}

test('a new lab5 branch restores the saved lab2 and lab4 CI history', async () => {
  const sources = await selectSources({ runId: 50093409796, runNumber: 13,
    runs: [run(50075491993, 12, 'lab4-testing'), run(42181738964, 8, 'lab2-testing')] });
  assert.ok(sources.some(source => source.run_id === 42181738964),
    'Old lab2 CI runs must remain in the cumulative Allure history after changing branches');
  assert.ok(sources.some(source => source.run_id === 50075491993));
});

test('existing lab5 history supplements rather than hides older branches', async () => {
  const sources = await selectSources({ runId: 50093494709, runNumber: 14,
    runs: [run(50093409796, 13, 'lab5-testing'), run(50075491993, 12, 'lab4-testing'), run(42181738964, 8, 'lab2-testing')] });
  assert.equal(sources.length, 3);
});

test('fork and current-run artifacts are never used as trusted history', async () => {
  const sources = await selectSources({ runId: 50093494709, runNumber: 14,
    runs: [run(50093494709, 14, 'lab5-testing'), run(50093409796, 13, 'lab5-testing', 'other/fork'), run(42181738964, 8, 'lab2-testing')] });
  assert.deepEqual(sources.map(source => source.run_id), [42181738964]);
});
