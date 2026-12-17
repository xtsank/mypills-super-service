# Перезапуск стенда ЛР4

Все команды выполняются из `/home/xtsank/study/sem7/testing+web/dev`.
Активный прогон остановить одним Ctrl+C в его терминале и дождаться экспорта.
Если остались контейнеры этого прогона: `make lab4-clean RUN=<RUN>`.
Артефакты эта команда сохраняет.

Настройки находятся в `docker-compose.lab4.yaml`: у API
`cpus: 1`, `mem_limit: 64m`, `memswap_limit: 64m`. PostgreSQL не имеет
контейнерных ограничений CPU/RAM и привязки к ядрам; параметры сервера
стандартные. Остальные сервисы стенда имеют `cpus: 1`, их лимиты памяти сохранены.

```bash
cd /home/xtsank/study/sem7/testing+web/dev
# Только если образы ещё не подготовлены или изменён код API:
# make lab4-build
make lab4-check
make monitoring-up

# Скрипт сам создаёт новые Docker-контейнеры и подключает общую Grafana:
python3 scripts/lab4-run.py run --profile steady --normal 8
```

Открыть <http://127.0.0.1:3000/d/mypills-lab4-live?from=now-15m&to=now&refresh=5s>
и обновить страницу после появления ссылки в терминале. До начала k6
HTTP-графики могут быть пустыми. Обычный `docker restart` не применяет
изменения Compose: нужен новый прогон с новым окружением.

Если Docker-служба остановлена: `sudo systemctl start docker`. Когда Docker
уже работает, перезапускать службу ради новых лимитов не нужно.

При 64 МиБ у API возможен OOM под большой нагрузкой. Старые уровни 128/64/256 VU
не описывают новую конфигурацию; их нужно измерить заново.

# Рост нагрузки по заданным ступеням:
python3 scripts/lab4-run.py run \
  --profile ramp \
  --steps 1,8,16,32,64,128,256,512

# Ровно 30 секунд нагрузки: плавный рост 1000 → 2000 VU.
# 4 ГиБ выделяются только k6; CPU генератора остаётся 1.
python3 scripts/lab4-run.py run \
  --profile ramp-linear \
  --start-vus 1000 --end-vus 2000 --duration 30 \
  --k6-memory-mib 4096

Подготовка 2000 аккаунтов выполняется перед этими 30 секундами и может занять
несколько минут. Прогрева и дополнительного завершения сессий в этом профиле
нет: в конце 30 секунд незавершённые сессии прерываются. Это отдельный короткий
стрессовый опыт, он не назначает уровни устойчивости вместо двух обычных ramp.

# Обычная нагрузка 32 VU → перегрузка 256 VU → возврат к 32:
python3 scripts/lab4-run.py run \
  --profile stress \
  --normal 32 \
  --stress 256

# 32 пользователя, 10% ошибочных бизнес-действий:
python3 scripts/lab4-run.py run \
  --profile steady-errors10 \
  --normal 32

# То же с 20% ошибочных действий:
python3 scripts/lab4-run.py run \
  --profile steady-errors20 \
  --normal 32



cd /home/xtsank/study/sem7/testing+web/dev

python3 scripts/lab4-run.py run \
  --profile ramp-linear \
  --start-vus 200 \
  --end-vus 1000 \
  --duration 150 \
  --k6-memory-mib 8172
