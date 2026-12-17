"""Generate the provisioned Grafana dashboard. No third-party modules needed."""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "lab4-prometheus"}
RUN = 'run_id="$run_id"'
LOAD = RUN + ',test_id=~"$test_id",phase=~"$phase"'
HTTP = LOAD + ',operation=~"$operation",outcome=~"$outcome"'
RESOURCE = RUN + ',container_label_com_docker_compose_project="mypills-lab4-$run_id",name!~"mypills-lab4-$run_id-k6-run-.*"'
MAIN = RESOURCE + ',container_label_com_docker_compose_service=~"app|db"'
TOOLS = RESOURCE + ',container_label_com_docker_compose_service=~"k6|prometheus|grafana|cadvisor"'
SERVICE = 'container_label_com_docker_compose_service'
NATIVE = f'k6_lab4_http_ms_seconds{{{HTTP}}}'
COLORS = ["green", "yellow", "blue", "orange", "red"]


def target(expr, legend="", instant=False, fmt="time_series"):
    return {"expr": expr, "legendFormat": legend, "datasource": DS,
            "editorMode": "code", "range": not instant, "instant": instant, "format": fmt}


def panel(identifier, title, x, y, w, h, targets, unit="short", description="", typ="timeseries"):
    for index, item in enumerate(targets):
        item["refId"] = chr(65 + index)
    return {
        "id": identifier, "title": title, "type": typ, "datasource": DS,
        "description": description, "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "min": 0,
            "color": {"mode": "palette-classic"}, "custom": {
                "drawStyle": "line", "lineInterpolation": "linear", "lineWidth": 1,
                "fillOpacity": 8, "showPoints": "never", "spanNulls": False,
                "axisPlacement": "auto", "scaleDistribution": {"type": "linear"}}}, "overrides": []},
        "options": {"tooltip": {"mode": "multi", "sort": "desc"},
                    "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True}},
    }


def color(p, name, value):
    p["fieldConfig"]["overrides"].append({"matcher": {"id": "byName", "options": name},
        "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": value}}]})


def variable(name, label, query, multi=True):
    return {"name": name, "label": label, "type": "query", "datasource": DS,
            "query": query, "definition": query, "refresh": 2, "sort": 1,
            "multi": multi, "includeAll": multi, "allValue": ".*" if multi else None,
            "current": {"text": "Все", "value": "$__all"} if multi else {}, "options": []}


def rps(outcome):
    base = f'k6_lab4_requests_total{{{LOAD},outcome="{outcome}"}}'
    # A missing outcome is zero only while the generator actually has traffic.
    return f'sum(rate({base}[30s])) or (0 * sum(rate(k6_lab4_requests_total{{{LOAD}}}[30s])))'


def build():
    panels = []
    for identifier, title, expr, unit, x in [
        (101, "HTTP-запросы за диапазон · оценка", f'sum(increase(k6_lab4_requests_total{{{LOAD}}}[$__range]))', "short", 0),
        (102, "Неожиданные ошибки · оценка", f'sum(increase(k6_lab4_requests_total{{{LOAD},outcome="unexpected_error"}}[$__range])) or (0 * sum(increase(k6_lab4_requests_total{{{LOAD}}}[$__range])))', "short", 6),
        (103, "Завершённые сессии · оценка", f'sum(increase(k6_lab4_sessions_finished_total{{{LOAD}}}[$__range]))', "short", 12),
        (104, "p95 HTTP за диапазон · оценка", f'histogram_quantile(0.95, sum(increase({NATIVE}[$__range])))', "s", 18),
    ]:
        p = panel(identifier, title, x, 0, 6, 3, [target(expr, instant=True)], unit,
            "Prometheus оценивает приращения между точками сбора. Точные итоги — в исходных данных k6.", "stat")
        p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "none", "textMode": "auto"}
        panels.append(p)

    p = panel(1, "Успешные и ошибочные запросы в секунду", 0, 3, 12, 8,
        [target(rps(outcome), name) for outcome, name in [
            ("success", "успешные"), ("expected_error", "ожидаемые отказы"), ("unexpected_error", "неожиданные ошибки")]], "reqps",
        "Клиентские результаты k6, окно 30 с. Включает вход. Ожидаемые 400/401 отделены от сбоев.")
    for name, value in [("успешные", "green"), ("ожидаемые отказы", "yellow"), ("неожиданные ошибки", "red")]:
        color(p, name, value)
    panels.append(p)

    active = (f'clamp_min(sum(k6_lab4_sessions_started_total{{{LOAD}}}) - '
              f'sum(k6_lab4_sessions_finished_total{{{LOAD}}}), 0)')
    p = panel(2, "Активные пользователи и выполняемые сессии", 12, 3, 12, 8,
        [target(f'sum(k6_vus{{{RUN},test_id=~"$test_id"}})', "виртуальные пользователи"),
         target(active, "сессии MyPills")], description="Сессии вычисляются по событиям k6. Межсессионные паузы не входят; действующие JWT не считаются сессиями. Фильтр фазы не применяется к VU.")
    color(p, "виртуальные пользователи", "green")
    color(p, "сессии MyPills", "yellow")
    panels.append(p)

    p = panel(8, "Загрузка процессора контейнеров", 0, 11, 12, 8,
        [target(f'100 * sum by ({SERVICE}) (rate(container_cpu_usage_seconds_total{{{MAIN}}}[30s]))', '{{' + SERVICE + '}}')], "percent",
        "100% — полностью занятый логический CPU. API ограничен одним CPU; у PostgreSQL нет CPU-квоты и привязки к ядрам, поэтому его загрузка может превышать 100%.")
    color(p, "app", "green"); color(p, "db", "yellow"); panels.append(p)
    p = panel(9, "Оперативная память контейнеров", 12, 11, 12, 8,
        [target(f'max by ({SERVICE}) (container_memory_working_set_bytes{{{MAIN}}})', '{{' + SERVICE + '}}')], "bytes",
        "Working set, байты. Не размер Go heap и не заранее зарезервированная память.")
    color(p, "app", "green"); color(p, "db", "yellow"); panels.append(p)

    percentiles = [(0.5, "p50"), (0.75, "p75"), (0.9, "p90"), (0.95, "p95"), (0.99, "p99")]
    p = panel(3, "p50 / p75 / p90 / p95 / p99 времени ответа HTTP", 0, 19, 24, 9,
        [target(f'histogram_quantile({q}, sum(rate({NATIVE}[30s])))', name) for q, name in percentiles], "s",
        "Клиентские задержки k6 по native histogram, окно 30 с. По умолчанию успешные ответы. Это приближённые перцентили, не усреднение p95 разных запросов.")
    for (_, name), value in zip(percentiles, COLORS): color(p, name, value)
    panels.append(p)

    p = panel(4, "Тепловая карта времени ответа HTTP", 0, 28, 12, 9,
        [target(f'sum(rate({NATIVE}[30s]))', fmt="heatmap")], "s",
        "Распределение клиентских задержек во времени. Цвет — интенсивность в интервале задержки; окно 30 с.", "heatmap")
    p["options"] = {"calculate": False, "cellGap": 1, "cellValues": {"unit": "reqps"},
        "color": {"mode": "scheme", "scheme": "Spectral", "steps": 64, "reverse": False, "scale": "linear"},
        "legend": {"show": True}, "tooltip": {"mode": "single", "showColorScale": True, "yHistogram": True},
        "yAxis": {"unit": "s", "axisPlacement": "left", "reverse": False},
        "filterValues": {"le": 0}, "showValue": "never"}
    panels.append(p)

    p = panel(5, "Пропускная способность · логарифмическая шкала", 12, 28, 12, 9,
        [target(f'({rps(outcome)}) > 0', name) for outcome, name in [
            ("success", "успешные"), ("expected_error", "ожидаемые отказы"), ("unexpected_error", "неожиданные ошибки")]], "reqps",
        "Те же RPS на логарифмической шкале. Нулевые значения пропущены, не заменены положительными.")
    p["fieldConfig"]["defaults"]["custom"]["scaleDistribution"] = {"type": "log", "log": 10}
    p["fieldConfig"]["defaults"].pop("min")
    for name, value in [("успешные", "green"), ("ожидаемые отказы", "yellow"), ("неожиданные ошибки", "red")]: color(p, name, value)
    panels.append(p)

    sql = f'mypills_db_operation_duration_seconds_bucket{{{RUN},mode=~"$db_mode",outcome="success"}}'
    p = panel(6, "p50 / p75 / p90 / p95 / p99 обращений к БД", 0, 37, 12, 9,
        [target(f'histogram_quantile({q}, sum by (le, mode) (rate({sql}[30s])))', name + " {{mode}}") for q, name in percentiles], "s",
        "Полные вызовы sqlx, включая получение результата; ожидание пула для транзакций видно отдельно. Чтения и записи разделены. Окно 30 с. SQL фильтруется по прогону и времени, без фильтров k6.")
    panels.append(p)
    targets = []
    for mode in ["read", "write"]:
        for outcome in ["success", "error"]:
            expr = f'sum(rate(mypills_db_operations_total{{{RUN},mode="{mode}",outcome="{outcome}"}}[30s]))'
            if outcome == "error":
                expr += f' or (0 * sum(rate(mypills_db_operations_total{{{RUN},mode="{mode}"}}[30s])))'
            targets.append(target(expr, f"{mode} {outcome}"))
    p = panel(7, "Чтения и записи БД в секунду", 12, 37, 12, 9, targets, "ops",
        "Один SQL-вызов — одно наблюдение. BEGIN/COMMIT/ROLLBACK учитываются отдельно. HTTP 400/401 не обязаны быть SQL-ошибками.")
    for name, value in [("read success", "green"), ("write success", "yellow"), ("read error", "red"), ("write error", "orange")]: color(p, name, value)
    panels.append(p)

    p = panel(10, "Входящий и исходящий сетевой трафик", 0, 46, 12, 8,
        [target(f'sum by ({SERVICE}) (rate(container_network_{direction}_bytes_total{{{MAIN},interface!="lo"}}[30s]))', label + ' {{' + SERVICE + '}}')
         for direction, label in [("receive", "входящий"), ("transmit", "исходящий")]], "Bps")
    panels.append(p)
    p = panel(11, "Чтение и запись на диск", 12, 46, 12, 8,
        [target(f'sum by ({SERVICE}) (rate(container_fs_{direction}_bytes_total{{{MAIN}}}[30s]))', label + ' {{' + SERVICE + '}}')
         for direction, label in [("reads", "чтение"), ("writes", "запись")]], "Bps",
        "Физические дисковые байты контейнеров. Чтения могут обслуживаться кэшем. Это не число SQL-операций.")
    panels.append(p)

    # One categorical chart contains both the ordinary histogram and its CDF.
    hist = f'sum(increase({NATIVE}[$__range]))'
    boundaries = [(0, .001, "≤1 мс"), (.001, .005, "1–5 мс"), (.005, .01, "5–10 мс"),
        (.01, .025, "10–25 мс"), (.025, .05, "25–50 мс"), (.05, .1, "50–100 мс"),
        (.1, .25, "100–250 мс"), (.25, .5, "250–500 мс"), (.5, 1, "0,5–1 с"),
        (1, 2.5, "1–2,5 с"), (2.5, 5, "2,5–5 с"), (5, "+Inf", ">5 с")]
    parts = []
    for index, (lo, hi, label) in enumerate(boundaries, 1):
        category = f"{index:02} · {label}"
        for expr, stat in [(f'histogram_fraction({lo}, {hi}, {hist}) * histogram_count({hist})', "Запросы"),
                           (f'100 * histogram_fraction(0, {hi}, {hist})', "Накопленная доля, %")]:
            parts.append(f'label_replace(label_replace(({expr}), "interval", "{category}", "", ""), "stat", "{stat}", "", "")')
    p = panel(12, "Распределение HTTP: гистограмма и накопленная доля", 0, 54, 24, 12,
        [target(" or ".join(parts), instant=True, fmt="table")], "short",
        "Зелёные столбцы — число запросов в интервале, левая ось. Синие — накопленная доля ≤ верхней границы, правая ось 0–100%. Распределение по запросам за выбранный диапазон, оценка по native histogram. Точные графики из сырых наблюдений добавит анализ результатов.", "barchart")
    p["transformations"] = [
        {"id": "groupingToMatrix", "options": {"columnField": "stat", "rowField": "interval", "valueField": "Value"}},
        {"id": "sortBy", "options": {"sort": [{"field": "interval", "desc": False}]}}
    ]
    p["options"] = {"orientation": "vertical", "xField": "interval", "xTickLabelRotation": -30,
        "groupWidth": .8, "barWidth": .9, "stacking": "none", "showValue": "never",
        "tooltip": {"mode": "multi"}, "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True}}
    color(p, "Запросы", "green"); color(p, "Накопленная доля, %", "blue")
    p["fieldConfig"]["overrides"].append({"matcher": {"id": "byName", "options": "Накопленная доля, %"},
        "properties": [{"id": "unit", "value": "percent"}, {"id": "min", "value": 0}, {"id": "max", "value": 100},
                       {"id": "custom.axisPlacement", "value": "right"}]})
    panels.append(p)

    panels.append({"id": 200, "type": "row", "title": "Диагностика стенда и генератора", "collapsed": False,
                   "gridPos": {"x": 0, "y": 66, "w": 24, "h": 1}, "panels": []})
    for identifier, title, expr, unit, x in [
        (201, "CPU генератора и мониторинга", f'100 * sum by ({SERVICE}) (rate(container_cpu_usage_seconds_total{{{TOOLS}}}[30s]))', "percent", 0),
        (202, "RAM генератора и мониторинга", f'max by ({SERVICE}) (container_memory_working_set_bytes{{{TOOLS}}})', "bytes", 12),
    ]:
        panels.append(panel(identifier, title, x, 67, 12, 8, [target(expr, '{{'+SERVICE+'}}')], unit))
    panels.append(panel(203, "Доступность API и сборщиков", 0, 75, 12, 7,
        [target(f'up{{{RUN}}}', '{{job}}')], description="1 — сбор успешен, 0 — цель недоступна. Пропуск означает отсутствие данных, а не ноль."))
    panels.append(panel(204, "Соединения с БД: заняты / свободны / лимит", 12, 75, 12, 7,
        [target(f'{metric}{{{RUN}}}', name) for metric, name in [
            ("go_sql_in_use_connections", "заняты"), ("go_sql_idle_connections", "свободны"), ("go_sql_max_open_connections", "лимит")]]))
    panels.append(panel(205, "OOM контейнеров", 0, 82, 12, 7,
        [target(f'sum by ({SERVICE}) (container_oom_events_total{{{RESOURCE}}})', '{{'+SERVICE+'}}')],
        description="Счётчик OOM с начала жизни контейнера. Перезапуски дополнительно проверяются через Docker inspect в артефактах проверки."))
    panels.append(panel(206, "Ожидание пула БД", 12, 82, 12, 7,
        [target(f'rate(go_sql_wait_count_total{{{RUN}}}[30s])', "ожиданий/с"),
         target(f'rate(go_sql_wait_duration_seconds_total{{{RUN}}}[30s])', "секунд ожидания/с")],
        description="Счётчики SQL-пула; задержки отдельных обращений представлены выше."))
    panels.append(panel(207, "Длительность пользовательских сессий", 0, 89, 12, 7,
        [target(f'histogram_quantile({q}, sum(rate(k6_lab4_session_ms_seconds{{{LOAD},outcome="completed"}}[30s])))', name)
         for q, name in percentiles], "s", "Включает внутренние паузы, исключает паузу между сессиями."))
    panels.append(panel(208, "Управление транзакциями БД · p95", 12, 89, 12, 7,
        [target(f'histogram_quantile(0.95, sum by (le, operation) (rate(mypills_db_transaction_control_duration_seconds_bucket{{{RUN},outcome="success"}}[30s])))', '{{operation}}')], "s"))

    return {
        "uid": "mypills-lab4", "title": "MyPills · ЛР №4 · Нагрузочное тестирование",
        "description": "12 основных графиков по согласованным образцам. CPU: 100% = 1 логический CPU. Перцентили и распределения Prometheus приближённые. Фазы и операции фильтруют k6; БД и ресурсы — по прогону и времени.",
        "schemaVersion": 41, "version": 1, "editable": False, "tags": ["MyPills", "lab4"],
        "timezone": "Europe/Moscow", "refresh": "5s", "time": {"from": "now-15m", "to": "now"},
        "timepicker": {"refresh_intervals": ["5s", "10s", "30s", "1m"]},
        "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
            "enable": True, "hide": False, "iconColor": "rgba(0, 211, 255, 1)", "name": "Фазы испытания",
            "type": "dashboard"}]},
        "templating": {"list": [
            variable("run_id", "Прогон", 'label_values(up{job="mypills-api"}, run_id)', False),
            variable("test_id", "Подзапуск", f'label_values(k6_lab4_requests_total{{{RUN}}}, test_id)'),
            variable("phase", "Фаза k6", f'label_values(k6_lab4_requests_total{{{RUN},test_id=~"$test_id"}}, phase)'),
            variable("operation", "Операция HTTP", f'label_values(k6_lab4_requests_total{{{LOAD}}}, operation)'),
            {"name": "outcome", "label": "Задержки HTTP", "type": "custom", "query": "success,expected_error,unexpected_error",
             "multi": True, "includeAll": True, "allValue": ".*", "options": [], "current": {"text": ["success"], "value": ["success"]}},
            {"name": "db_mode", "label": "Операции БД", "type": "custom", "query": "read,write", "multi": True,
             "includeAll": True, "allValue": ".*", "options": [], "current": {"text": "Все", "value": "$__all"}},
        ]}, "panels": panels,
    }


if __name__ == "__main__":
    Path(__file__).with_name("lab4.json").write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n")
