"""Offline figures from preserved observations, never run while load is active."""
import math

from .analysis import PERCENTILES, rate_bins, sql_window, stats


def render(out, meta, summary, data, prom):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np

    plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 10, 'axes.grid': True,
                         'grid.alpha': .22, 'svg.fonttype': 'none'})
    destination = out / 'plots'
    destination.mkdir(exist_ok=True)
    origin, schedule = meta['origin'], meta['plan']
    duration = min(schedule['duration_seconds'], max(0, meta['ended'] - origin))
    edges = np.r_[np.arange(0, max(duration, .001), 10), max(duration, .001)]
    centers = (edges[1:] + edges[:-1]) / 2
    bins = rate_bins(data['http'], 0, max(duration, .001))
    measured = [p for p in schedule['phases'] if p['kind'] not in ('warmup', 'transition')]
    rows = [r for r in data['http'] if r['outcome'] == 'success' and any(
        p['start'] <= r['start'] and r['time'] < p['end'] for p in measured)]
    figures = []

    def figure(name, title, ylabel, time=True):
        fig, ax = plt.subplots(figsize=(12, 4.8), layout='constrained')
        ax.set_title(title + (' — ПРОВЕРКА ИНСТРУМЕНТОВ' if meta['validation_only'] else ''))
        ax.set_ylabel(ylabel)
        if time:
            ax.set_xlabel('Время от начала нагрузки, с')
            ax.set_xlim(0, max(duration, 1))
            for phase in schedule['phases']:
                if phase['start'] > duration:
                    continue
                if phase['kind'] in ('warmup', 'transition'):
                    ax.axvspan(phase['start'], min(phase['end'], duration), color='gray', alpha=.14)
                ax.axvline(phase['start'], color='gray', lw=.5)
        return fig, ax

    def save(fig, ax, name):
        handles, labels = ax.get_legend_handles_labels()
        if handles:
            ax.legend(loc='best', fontsize=8, ncol=2)
        if not ax.lines and not ax.collections and not ax.patches:
            ax.text(.5, .5, 'Нет наблюдений', transform=ax.transAxes, ha='center')
        for extension in ('png', 'svg'):
            fig.savefig(destination / f'{name}.{extension}', dpi=130)
        plt.close(fig)
        figures.append(name)

    for name, logarithmic in [('01-http-rps', False), ('05-http-rps-log', True)]:
        fig, ax = figure(name, 'Успешные и ошибочные запросы в секунду' + (' — логарифмическая шкала' if logarithmic else ''), 'запросов/с')
        for key, label, color in [('success_rps', 'успешные', '#238443'), ('expected_error_rps', 'ожидаемые ошибки', '#d99b00'), ('unexpected_error_rps', 'неожиданные ошибки', '#d73027')]:
            ax.plot([(b['start']+b['end'])/2 for b in bins], [b[key] if not logarithmic or b[key] > 0 else float('nan') for b in bins], label=label, color=color)
        if logarithmic:
            ax.set_yscale('log')
        save(fig, ax, name)

    fig, ax = figure('02-users', 'Виртуальные пользователи и выполняемые сессии', 'количество')
    ax.plot([t for t,v in data['vus']], [v for t,v in data['vus']], label='VU')
    targets=[(p['start'],p['from_vus']) for p in schedule['phases']]+[(schedule['duration_seconds'],schedule['phases'][-1]['target'])]
    ax.plot(*zip(*targets),linestyle=':',color='gray',label='заданная нагрузка')
    active, times, values = 0, [0], [0]
    for t, delta, _kind in data['events']:
        active += delta
        times.append(t)
        values.append(active)
    ax.step(times, values, where='post', label='сессии')
    save(fig, ax, '02-users')

    fig, ax = figure('03-http-percentiles', 'HTTP p50/p75/p90/p95/p99 — успешные запросы', 'мс')
    windows = [stats([r['ms'] for r in data['http'] if r['outcome'] == 'success' and lo <= r['start'] and r['time'] < hi]) for lo,hi in zip(edges,edges[1:])]
    for p in PERCENTILES:
        ax.plot(centers, [v[f'p{p}'] for v in windows], label=f'p{p}')
    save(fig, ax, '03-http-percentiles')

    fig, ax = figure('04-http-heatmap', 'Тепловая карта HTTP — успешные запросы', 'мс (симметричная логарифмическая шкала)')
    latency_edges = np.array([0, .1, .5, 1, 2.5, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000])
    successful = [r for r in data['http'] if r['outcome'] == 'success']
    counts, _, _ = np.histogram2d([r['time'] for r in successful], [r['ms'] for r in successful], bins=(edges,latency_edges))
    mesh = ax.pcolormesh(edges,latency_edges,np.ma.masked_equal(counts.T,0),cmap='viridis',shading='auto')
    ax.set_yscale('symlog',linthresh=.1)
    fig.colorbar(mesh,ax=ax,label='число запросов в интервале (до 10 с)')
    save(fig,ax,'04-http-heatmap')

    fig,ax = figure('06-sql-percentiles','Операции БД p50/p75/p90/p95/p99 — оценка по гистограмме','мс')
    sql_windows = [sql_window(prom,origin,lo,hi) for lo,hi in zip(edges,edges[1:])]
    for mode in ('read','write'):
        for p in PERCENTILES:
            ax.plot(centers,[s.get(mode,{}).get(f'p{p}') * 1000 if s.get(mode,{}).get(f'p{p}') is not None else float('nan') for s in sql_windows],label=f'{mode} p{p}',lw=1)
    save(fig,ax,'06-sql-percentiles')

    fig,ax = figure('07-sql-rps','Чтение и запись БД в секунду — оценка по счётчикам','операций/с')
    from .analysis import sql_rates
    sql_bins = sql_rates(prom,origin,0,max(duration,.001))['bins']
    for key in sorted({key for b in sql_bins for key in b if key not in ('start','end','partial')}):
        ax.plot([(b['start']+b['end'])/2 for b in sql_bins],[b.get(key,float('nan')) for b in sql_bins],label=key)
    save(fig,ax,'07-sql-rps')

    resources = [('08-cpu','Загрузка процессора контейнеров','% (100% = один логический CPU)', ['cpu_percent'],1),
                 ('09-ram','Оперативная память контейнеров','МиБ',['ram_bytes'],1024**2),
                 ('10-network','Входящий и исходящий сетевой трафик','КиБ/с',['network_rx_bps','network_tx_bps'],1024),
                 ('11-disk','Дисковое чтение и запись','КиБ/с',['disk_read_bps','disk_write_bps'],1024)]
    for name,title,units,metrics,scale in [*resources, *[(n+'-diagnostics',t+' — генератор и мониторинг',u,m,s) for n,t,u,m,s in resources]]:
        fig,ax = figure(name,title,units)
        for metric in metrics:
            for series in prom.get('series',{}).get(metric,[]):
                service = series['metric'].get('container_label_com_docker_compose_service','unknown')
                if (service in ('app','db')) == name.endswith('-diagnostics'):
                    continue
                points = [(float(t)-origin,float(v)/scale) for t,v in series.get('values',[]) if origin <= float(t) <= origin+duration]
                if points:
                    label={'network_rx_bps':'входящий','network_tx_bps':'исходящий','disk_read_bps':'чтение','disk_write_bps':'запись'}.get(metric,'')
                    ax.plot(*zip(*points),label=f'{service} {label}',lw=1)
        save(fig,ax,name)

    def distribution(name,title,values):
        fig,ax = figure(name,title,'число наблюдений',time=False)
        ax.set_xlabel('Задержка, мс')
        values = sorted(values)
        if values:
            ax.hist(values,bins=min(50,max(5,int(math.sqrt(len(values))))),alpha=.6,label='гистограмма')
            other = ax.twinx()
            other.step(values,100*np.arange(1,len(values)+1)/len(values),where='post',color='#d73027',label='CDF')
            other.set_ylabel('Накопленная доля, %')
            other.set_ylim(0,100)
            other.grid(False)
            other.legend(loc='lower right',fontsize=8)
        save(fig,ax,name)

    distribution('12-http-distribution','Распределение задержек HTTP — измеряемые фазы',[r['ms'] for r in rows])
    for operation in sorted({r['operation'] for r in rows}):
        distribution('http-'+operation,'HTTP '+operation+' — измеряемые фазы',[r['ms'] for r in rows if r['operation']==operation])

    # SQL distribution cannot be reconstructed exactly; show bucket masses and CDF at bounds.
    for mode in ('read','write'):
        aggregated = {}
        for phase in summary['phases']:
            if phase['kind'] in ('warmup','transition'):
                continue
            for bound,count in phase['sql'].get(mode,{}).get('buckets',[]):
                aggregated[bound] = aggregated.get(bound,0)+count
        boundaries = sorted(aggregated,key=lambda b: float(b))
        fig,ax = figure('sql-'+mode+'-distribution','Распределение БД '+mode+' — приближённое','операций',time=False)
        if boundaries:
            cumulative = np.array([aggregated[b] for b in boundaries])
            mass = np.diff(np.r_[0,cumulative])
            labels = [f'≤{float(b)*1000:g}' if b!='+Inf' else '+Inf' for b in boundaries]
            ax.bar(range(len(mass)),mass,label='интервалы гистограммы')
            ax.set_xticks(range(len(mass)),labels,rotation=60,fontsize=7)
            ax.set_xlabel('Верхняя граница интервала, мс')
            other=ax.twinx()
            if cumulative[-1]>0:
                other.plot(range(len(mass)),100*cumulative/cumulative[-1],color='#d73027')
            other.set_ylim(0,100)
            other.set_ylabel('Накопленная доля, %')
            other.grid(False)
        save(fig,ax,'sql-'+mode+'-distribution')

    fig,ax=figure('rps-distribution','Распределение темпа по полным интервалам 10 с','число интервалов',time=False)
    values=[b['rps'] for p in summary['phases'] if p['kind'] not in ('warmup','transition') for b in p['rps_bins'] if not b['partial']]
    if values:
        ax.hist(values,bins=min(20,max(5,len(values))),histtype='step',label='HTTP RPS')
    for mode in ('read','write'):
        values=[b.get(mode+'_success',0) for p in summary['phases'] if p['kind'] not in ('warmup','transition') for b in p['sql_rates']['bins'] if not b['partial'] and mode+'_success' in b]
        if values:
            ax.hist(values,bins=min(20,max(5,len(values))),histtype='step',label='SQL '+mode+'/s — оценка')
    ax.set_xlabel('запросов или операций/с')
    save(fig,ax,'rps-distribution')
    return sorted(figures,key=lambda n:(not(n[:2].isdigit() and not n.endswith('-diagnostics')),n))
