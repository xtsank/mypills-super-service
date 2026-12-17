"""Compare independent repeats; never average percentiles."""
import copy
import hashlib
import json
from .profiles import PROFILES


def fingerprint(comparison, include_plan=True):
    value = copy.deepcopy(comparison)
    if include_plan:
        value['plan'].pop('repeat',None)
    else:
        value.pop('plan',None)
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def pairs(records):
    grouped = {}
    for meta,summary in records:
        if not summary.get('eligible_for_capacity') or meta.get('validation_only'):
            continue
        key=(meta['profile'],fingerprint(meta['comparison']))
        bucket=grouped.setdefault(key,{})
        old=bucket.get(meta['repeat'])
        if old is None or meta['created_utc'] > old[0]['created_utc']:
            bucket[meta['repeat']]=(meta,summary)
    result={}
    for (profile,_),repeats in grouped.items():
        if set(repeats)!={1,2}:
            continue
        pair=[repeats[1],repeats[2]]
        if profile not in result or pair[1][0]['created_utc'] > result[profile][1][0]['created_utc']:
            result[profile]=pair
    return result


def levels_from(pair):
    first,second=[summary for _,summary in pair]
    steps=[]
    for left,right in zip(first['phases'],second['phases']):
        if 'evaluation' in left:
            steps.append((left['target'],left['evaluation']['stable'] and right['evaluation']['stable']))
    stable=[vu for vu,good in steps if good]
    if not stable or not steps[0][1]:
        return None,'Нет устойчивого начального уровня; сначала нужна диагностика.'
    highest=max(stable)
    failed=[vu for vu,good in steps if not good and vu>highest]
    if not failed:
        return None,f'Предел не найден: устойчива ступень {highest}. Нужны два разведочных ramp с расширенными ступенями до 512 VU; при 512 фиксируется только нижняя оценка.'
    stress=max(2*highest,min(failed))
    if stress>512:
        return None,'Для выбранного Nstress превышена граница 512 VU; нужен пересмотр стенда/плана.'
    if any(not good and vu<highest for vu,good in steps):
        return None,'Устойчивость немонотонна по ступеням; разберите повторы перед назначением нагрузки.'
    return {'stable':highest,'normal':max(1,highest//2),'stress':stress,
            'ramp_runs':[meta['run'] for meta,_ in pair],
            'base_fingerprint':fingerprint(pair[0][0]['comparison'],include_plan=False)},'Уровни назначены по сопоставимым повторам ramp.'


def report(root):
    root.mkdir(parents=True,exist_ok=True)
    records=[]
    for path in sorted(root.glob('*/summary.json')):
        meta_path=path.parent/'run.json'
        if meta_path.exists():
            records.append((json.loads(meta_path.read_text()),json.loads(path.read_text())))
    matched=pairs(records)
    lines=['# ЛР №4 — сравнение прогонов','',
           'Каждый повтор показан отдельно; перцентили повторов не усредняются. Проверочные, неполные и невалидные прогоны не назначают уровни нагрузки.','',
           '| Профиль | Повтор | Запуск | Статус | p95, мс | Запросов | Качество |',
           '| --- | --- | --- | --- | --- | --- | --- |']
    for meta,summary in records:
        p95=summary.get('latency_ms',{}).get('p95')
        quality='validation' if meta.get('validation_only') else 'допущен' if summary.get('eligible_for_capacity') else 'исключён'
        lines.append(f"| {meta['profile']} | {meta['repeat']} | [{meta['run']}]({meta['run']}/summary.md) | {meta['status']} | {p95 if p95 is not None else '—'} | {summary.get('measured_requests',0)} | {quality} |")
    lines+=['','## Сопоставимые пары','']
    for profile in PROFILES:
        pair=matched.get(profile)
        lines.append(f"- `{profile}`: " + (', '.join(meta['run'] for meta,_ in pair) if pair else 'пары пока нет'))
    levels,message=(levels_from(matched['ramp']) if 'ramp' in matched else (None,'Нужны два валидных сопоставимых ramp: REPEAT=1 и REPEAT=2.'))
    levels_path=root/'levels.json'
    if levels:
        levels_path.write_text(json.dumps(levels,ensure_ascii=False,indent=2)+'\n')
    elif levels_path.exists():
        levels_path.unlink()
    lines+=['','## Уровни нагрузки','',message]
    if levels:
        lines += ['',f"Nstable={levels['stable']}, Nnormal={levels['normal']}, Nstress={levels['stress']}."]
    complete=all(profile in matched for profile in PROFILES)
    same_base=complete and len({fingerprint(pair[0][0]['comparison'],False) for pair in matched.values()})==1
    lines+=['','## Полнота серии','', 'Все пять профилей имеют сопоставимые повторы в одинаковом окружении.' if same_base else 'Полная сопоставимая серия из десяти прогонов ещё не собрана.']
    lines += ['','## Стресс и ошибочные действия','']
    for profile in ('stress','steady','steady-errors10','steady-errors20'):
        for _meta,summary in matched.get(profile,[]):
            if profile=='stress':
                recovery=summary['recovery']
                lines.append(f"- {summary['run']}: перегрузка {'наблюдалась' if summary['overload_observed'] else 'не подтверждена'}, восстановление: {str(recovery['seconds'])+' с' if recovery['observed'] else 'не подтверждено за отведённое время'}.")
            else:
                phase=next(p for p in summary['phases'] if p['kind']=='measure')
                lines.append(f"- {summary['run']}: фактические ошибочные действия {phase['actual_error_percent']}%; полезный RPS (среднее полных окон): {phase['rps']['useful_rps']['mean']}; ошибки корректных действий: {phase['correct_action_error_rate']}.")
    (root/'report.md').write_text('\n'.join(lines)+'\n')
    print(root/'report.md')
    print(message)
    return 0
