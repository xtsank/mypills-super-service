#!/usr/bin/env python3
"""Lab4 reproducible runs, offline analysis and paired summaries."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sys

from lab4lib import runner
from lab4lib.profiles import RUN_PROFILES


def analyze(run):
    if Path(sys.executable).absolute() != runner.PYTHON.absolute() and sys.prefix != str(runner.PYTHON.parent.parent):
        if not runner.PYTHON.exists():
            raise ValueError('Сначала make lab4-build: нужен matplotlib.')
        os.execv(str(runner.PYTHON),[str(runner.PYTHON),str(Path(__file__).resolve()),'analyze','--run',run])
    from lab4lib.analysis import analyze as calculate, markdown
    from lab4lib.plots import render
    os.environ.setdefault('MPLCONFIGDIR',str(runner.ROOT/'.tools/lab4-matplotlib'))
    s=runner.stand()
    out=s['directory'](run)
    meta=json.loads((out/'run.json').read_text())
    if meta.get('origin') is None:
        summary={'run':run,'profile':meta['profile'],'repeat':meta['repeat'],'status':meta['status'],
                 'validation_only':meta['validation_only'],'eligible_for_capacity':False,
                 'quality':{'issues':[{'code':'load_not_started'}],'warnings':[]}}
        s['save'](out/'summary.json',summary)
        (out/'summary.md').write_text(f"# {run}\n\nНагрузка не началась. Данные подготовки и причины сохранены в run.json и журналах.\n")
    else:
        summary,data,prom=calculate(out)
        summary['analysis_code_hashes']=s['hashes']([runner.ROOT/'scripts/lab4-run.py',runner.ROOT/'scripts/lab4lib'])
        s['save'](out/'summary.json',summary)
        figures=render(out,meta,summary,data,prom)
        lines=markdown(summary)
        for name in figures:
            lines += [f'![{name}](plots/{name}.png)',f'[SVG](plots/{name}.svg)','']
        (out/'summary.md').write_text('\n'.join(lines)+'\n')
    if (out/'artifacts.tar.gz').exists():
        runner.archive(out)
    print(out/'summary.md')
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest='action',required=True)
    for action in ('check','build','report'):
        subs.add_parser(action).add_argument('--lab6', action='store_true')
    for action in ('analyze','clean'):
        command = subs.add_parser(action)
        command.add_argument('--run',required=True)
        command.add_argument('--lab6',action='store_true')
    load=subs.add_parser('run')
    profile=os.getenv('LAB4_PROFILE','ramp')
    load.add_argument('--profile',choices=RUN_PROFILES,default='ramp' if profile=='full' else profile)
    load.add_argument('--repeat',type=int,default=int(os.getenv('LAB4_REPEAT','1')))
    load.add_argument('--run',default=os.getenv('LAB4_RUN') or None)
    load.add_argument('--normal',type=int,default=int(os.environ['LAB4_NORMAL']) if os.getenv('LAB4_NORMAL') else None)
    load.add_argument('--stress',type=int,default=int(os.environ['LAB4_STRESS']) if os.getenv('LAB4_STRESS') else None)
    load.add_argument('--steps',type=lambda v:[int(n) for n in v.split(',')],default=os.getenv('LAB4_STEPS') or None)
    load.add_argument('--start-vus',type=int,help='Начальное число VU для ramp-linear')
    load.add_argument('--end-vus',type=int,help='Конечное число VU для ramp-linear (до 2000)')
    load.add_argument('--duration',type=int,help='Длительность ramp-linear в секундах, без прогрева')
    load.add_argument('--measure-seconds',type=int,help='Длительность измерения короткого steady')
    load.add_argument('--warmup-seconds',type=int,help='Длительность прогрева короткого steady')
    load.add_argument('--grace-seconds',type=int,help='Время завершения сессий короткого steady')
    load.add_argument('--k6-memory-mib',type=int,default=768,help='Лимит памяти генератора в МиБ')
    load.add_argument('--validation',action='store_true',default=os.getenv('LAB4_VALIDATION')=='1')
    load.add_argument('--port',type=int,default=18440)
    load.add_argument('--lab6',action='store_true',help='Сохранять отдельный прогон ЛР №6')
    load.add_argument('--series',default=None,help='Идентификатор серии ЛР №6')
    load.add_argument('--batch',default=None,help='Общий идентификатор повторов')
    load.add_argument('--cycle',type=int,default=None,help='Номер цикла повторов')
    load.add_argument('--tracing',choices=('on','off'),default='off')
    load.add_argument('--log-level',choices=('info','debug'),default='info')
    args=parser.parse_args()
    if args.action == 'run' and args.profile == 'lab6-remaining' and not args.lab6:
        parser.error('Профиль lab6-remaining доступен только с --lab6')
    if args.action == 'run' and not args.lab6 and any(getattr(args, name) is not None for name in ('measure_seconds', 'warmup_seconds', 'grace_seconds')):
        parser.error('Короткие настройки доступны только с --lab6')
    if getattr(args, 'lab6', False):
        os.environ['LAB6_EXPERIMENT']='1'
        os.environ['LAB6_LOG_LEVEL']=getattr(args, 'log_level', 'info')
        os.environ['LAB6_TRACING']=getattr(args, 'tracing', 'off')
    elif args.action == 'run' and (args.tracing != 'off' or args.log_level != 'info'):
        parser.error('Для настроек трассировки и логирования укажите --lab6')
    if args.action=='check':
        runner.check()
    elif args.action=='build':
        runner.build()
    elif args.action=='run':
        return runner.run(args)
    elif args.action=='analyze':
        return analyze(args.run)
    elif args.action=='report':
        from lab4lib.report import report
        return report(runner.stand()['RUNS'])
    elif args.action=='clean':
        s=runner.stand()
        out=s['directory'](args.run)
        # Data files are retained. Only this explicitly named Compose project is removed.
        mutex_path=runner.ROOT/'.tools/lab4/run.lock'
        mutex_path.parent.mkdir(parents=True,exist_ok=True)
        with mutex_path.open('a') as mutex:
            try:
                fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('Прогон ещё работает. Остановите его Ctrl+C и дождитесь сохранения данных.') from error
            s['compose'](args.run,'--profile','load','down','--volumes','--remove-orphans')
        print(f'Стенд удалён; результаты сохранены: {out}')
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (ValueError,OSError) as error:
        print(f'ЛР №4: {error}',file=sys.stderr)
        sys.exit(1)
