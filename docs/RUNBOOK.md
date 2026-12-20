# Runbook: финальный проект Campus Wallet (B1–B9 + живое демо)

Всё ниже запускается на твоей Ubuntu VM в папке endterm-репозитория
(`~/Downloads/campus-wallet`). Числа для отчёта берутся только из твоих прогонов:
каждый скрипт сам пишет сырой вывод в `evidence/final/`.

## 0. Подготовка (один раз)

**Ресурсы VM.** Три ноды YugabyteDB + MinIO + API + 2 воркера ≈ 4–6 ГБ RAM. Дай VM
минимум 8 ГБ RAM и 15 ГБ свободного диска (на endterm был low disk у yb1), закрой
браузер с лишними вкладками. Проверка: `free -h`, `df -h ~`.

**Перенос файлов в репозиторий** (папка `.git` остаётся, endterm-история и теги целы):

```bash
cd ~/Downloads
unzip campus-wallet-final.zip -d /tmp/cwf          # архив из проекта
cd ~/Downloads/campus-wallet
git status                                         # должно быть чисто
cp -r /tmp/cwf/campus-wallet-final/. .             # .env не перезаписывается (его нет в архиве)
# Windows: делай всё в WSL2 Ubuntu (Docker Desktop + WSL2), репозиторий клонируй в ~/ внутри WSL, не в /mnt/c
git status --short                                 # видно новые/изменённые файлы
```

**.env** — дополни свой существующий `.env` (секреты не меняй):

```bash
RUN_ID=cw-final-01          # новый RUN_ID для финала (endterm остаётся cw-endterm-02 в БД)
DATABASE_URL=postgresql://yugabyte:yugabyte@yb1:5433,yb2:5433,yb3:5433/yugabyte?target_session_attrs=any
WORKER_DELAY_SECONDS=0
LEASE_SECONDS=15
```

Перед каждой командой compose: `set -a; source .env; set +a`.
Если порт 8000 опять занят чужим контейнером: `docker ps --filter publish=8000`, останови его.

## День 1 — B1 кластер, B2/B3 кошелёк

### B1. Три ноды YugabyteDB

```bash
set -a; source .env; set +a
docker compose up -d yb1 minio                     # endterm-данные на месте
docker compose --profile cluster up -d yb2 yb3
docker compose exec yb1 bin/ysqlsh -h yb1 -U yugabyte -d yugabyte \
  -c 'SELECT host,port,node_type,cloud,region,zone FROM yb_servers() ORDER BY host;'
docker compose exec yb1 bin/yugabyted status --base_dir=/home/yugabyte/yb_data   # Replication Factor: 3
docker compose --profile cluster up -d --build api backup-worker-1 backup-worker-2
docker compose --profile cluster logs api | grep SCHEMA      # [SCHEMA-MIGRATED] один раз
curl http://localhost:8000/health
```

Скриншоты: yb_servers (3 строки), `yugabyted status` с RF 3, UI http://localhost:15433
(вкладка Nodes и Tablets), health с RUN_ID. Endterm-файл виден через
`docker compose exec yb1 bin/ysqlsh -h yb1 -U yugabyte -d yugabyte -c "SELECT file_id,run_id,status FROM files WHERE run_id='cw-endterm-02';"`

⚠️ После перехода на RF 3 одна yb1 больше не стартует (ей нужно большинство мастеров).
Всегда запускай с `--profile cluster`.

### B2. Счета и первый перевод

```bash
curl -s -X POST http://localhost:8000/accounts -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"owner_name":"Alikhan-'$RUN_ID'","initial_balance":"1000.00"}'
curl -s -X POST http://localhost:8000/accounts -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"owner_name":"Dana-'$RUN_ID'","initial_balance":"100.00"}'
curl -s http://localhost:8000/accounts
export SENDER_ID='<uuid Alikhan>' RECEIVER_ID='<uuid Dana>' PAYMENT_KEY="pay-$RUN_ID-001"
curl -s -X POST http://localhost:8000/transfers -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Idempotency-Key: $PAYMENT_KEY" -H 'Content-Type: application/json' \
  -d '{"from_account":"'$SENDER_ID'","to_account":"'$RECEIVER_ID'","amount":"25.00"}' | tee evidence/final/b2_transfer.json
export TRANSFER_ID='<transfer_id из ответа>'
curl -s http://localhost:8000/accounts | tee evidence/final/b2_balances.json
curl -s "http://localhost:8000/ledger/$TRANSFER_ID" | tee evidence/final/b2_ledger.json
curl -s "http://localhost:8000/transfers/$TRANSFER_ID"        # через пару секунд: RECEIPT_READY, BACKED_UP
```

Ожидаем: 975.00 / 125.00, один DEBIT и один CREDIT по 25.00, receipt PENDING → UPLOADED → BACKED_UP.

### B3. Идемпотентность и гонка за последние 100

```bash
# повтор того же ключа: тот же transfer_id, HTTP 200, баланс не меняется
curl -s -w ' HTTP%{http_code}\n' -X POST http://localhost:8000/transfers -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Idempotency-Key: $PAYMENT_KEY" -H 'Content-Type: application/json' \
  -d '{"from_account":"'$SENDER_ID'","to_account":"'$RECEIVER_ID'","amount":"25.00"}' | tee evidence/final/b3_replay.txt
curl -s "http://localhost:8000/ledger/$TRANSFER_ID"            # всё ещё 2 записи
scripts/b3_race.sh                                            # 201 + 409, баланс 20.00, ровно 1 перевод
```

Коммиты дня: `scripts/build_final_history.sh day1`, затем `git push origin main`.

## День 2 — B4 квитанция, B5 lease, B7 тесты

### B4. Квитанция и её бэкап

```bash
export RECEIPT_FILE_ID=$(curl -s "http://localhost:8000/transfers/$TRANSFER_ID" | python3 -c "import json,sys;print(json.load(sys.stdin)['receipt']['file_id'])")
curl -s "http://localhost:8000/files/$RECEIPT_FILE_ID"
curl -sL "http://localhost:8000/files/$RECEIPT_FILE_ID/download/original" -o receipt-original.json
curl -sL "http://localhost:8000/files/$RECEIPT_FILE_ID/download/backup" -o receipt-backup.json
sha256sum receipt-original.json receipt-backup.json | tee evidence/final/b4_hashes.txt
cat receipt-original.json | tee evidence/final/b4_receipt.json
```

В JSON: run_id, transfer_id, from/to, amount, две записи ledger. Хэши совпадают.
Можно показать и восстановление квитанции:
`docker compose exec api python scripts/simulate_loss.py originals/$RUN_ID/receipts/$TRANSFER_ID.json`,
затем `curl -s -X POST -H "X-Admin-Token: $ADMIN_TOKEN" http://localhost:8000/files/$RECEIPT_FILE_ID/restore`.

### B5. Падение воркера посреди задачи

```bash
scripts/b5_lease_recovery.sh          # ~45 с, всё пишет в evidence/final/b5_lease_recovery.txt
```

Скрипт сам ставит WORKER_DELAY_SECONDS=10, загружает файл, ждёт RUNNING, убивает
(`docker compose kill`) именно того воркера, который взял задачу, и ждёт, пока второй
заберёт её после истечения lease (attempts 1 → 2, VERIFIED), потом возвращает задержку 0.
Скриншоты: строки RUNNING/worker-X attempts=1 → RUNNING/worker-Y attempts=2 → VERIFIED.

### B7. Сверка и тесты

```bash
docker compose exec api python scripts/reconcile.py | tee evidence/final/b7_reconcile.json
docker compose exec yb1 bin/ysqlsh -h yb1 -U yugabyte -d yugabyte \
  -c 'SELECT run_id,sum(balance) AS total_balance FROM accounts GROUP BY run_id;' | tee evidence/final/b7_sql_totals.txt
docker compose exec api pytest -q tests/test_integration.py 2>&1 | tee evidence/final/b7_pytest_integration.txt
docker compose exec api pytest -q 2>&1 | tee evidence/final/b7_pytest_all.txt
```

Ожидаем `"ok": true`, 6 passed и полный набор passed (в песочнице было 49).

Коммиты дня: `scripts/build_final_history.sh day2`, `git push origin main`.

## День 3 — B6 Raft, B8 деплой, B9 нагрузка

### B6. Отказ нод (≈ 6 минут, ничего не трогай во время прогона)

```bash
scripts/b6_raft_experiment.sh
cat evidence/final/b6/summary.json
```

Что делает: 20 с базовая линия → стоп ноды с лидерами (yb2 или yb3) на 60 с → старт →
стоп yb2 и yb3 вместе на ~60 с (большинство потеряно) → старт → сверка до/после.
Всё время идёт probe: перевод 0.01 каждые 0.5 с, в `probe.csv` каждая строка с временем,
кодом и задержкой. Пока идёт эксперимент, открой http://localhost:15433 → Tablets и сделай
скриншоты (до, во время одной упавшей ноды, после).

Что записать в отчёт из своих файлов: сколько секунд до ухода лидеров с упавшей ноды
(строка `no tablet leaders left ... after ~N s` в `events.log`), сколько запросов упало в
фазе 1 и сколько длилось окно (`failure_windows` в `summary.json`), что в фазе 3 все
записи получали 503 (честный отказ, без «фейкового» успеха), и что `reconcile_after.json`
`ok: true`.

### B8. Чистый деплой из тега + redeploy

Тег ставится в день 4; для B8 можно деплоить из `main`, а после тега повторить. Чистый клон
в другую папку создаст НОВЫЕ тома (имя проекта = имя папки), поэтому сначала останови
рабочий стек: `docker compose --profile cluster down` (без `-v`!).

```bash
cd ~ && git clone https://github.com/pechennySudar/campus-wallet campus-wallet-deploy
cd campus-wallet-deploy && git checkout main       # после дня 4: git checkout final-release
cp ~/Downloads/campus-wallet/.env .env             # те же значения
set -a; source .env; set +a
docker compose --profile cluster up -d --build
docker compose --profile cluster ps                # 7 сервисов
scripts/b8_deploy_check.sh                         # smoke: health, перевод, бэкап квитанции, restore, redeploy
```

Результат в `evidence/final/b8_deploy.txt` этой папки: скопируй его в основной репозиторий.
После этого `docker compose --profile cluster down` здесь и снова `up -d` в основной папке.

### B9. Нагрузка 1 / 5 / 10 клиентов

```bash
cd ~/Downloads/campus-wallet && set -a; source .env; set +a
scripts/b9_load_levels.sh
cat evidence/final/b9_load.jsonl               # 3 строки JSON
xdg-open evidence/final/b9_load.svg            # график для слайда 10
```

Все уровни: 50 запросов по 1.00, свои ключи, одни и те же настройки воркеров.
Важно для объяснения: все запросы идут с одного счёта, поэтому они упираются в блокировку
одной строки (hot account) — рост задержки с ростом конкуренции ожидаем.

### Манифест

Заполни `evidence/final/run_manifest_final.txt` (шаблон в репо), закоммить:
`scripts/build_final_history.sh day3`, `git push origin main`.

## День 4 — отчёт, слайды, тег

1. В `report/FINAL_REPORT.md` замени каждый `[FILL ...]` числом из `evidence/final/`
   (поиск: `grep -n FILL report/FINAL_REPORT.md`). Ничего не придумывай: если чего-то нет,
   так и пиши.
2. Слайды `slides/Final_Slides.pptx`: те же числа + график + 3–4 скриншота.
3. `scripts/build_final_history.sh day4` → коммит + тег `final-release`,
   `git push origin main && git push origin final-release`.

Если до защиты меньше 4 дней — делай дни подряд, главное по реальному времени работы.
`scripts/build_final_history.sh status` показывает, что уже закоммичено.

## Живое демо на защите (10 минут)

Перед защитой: стек поднят (`docker compose --profile cluster up -d`), `curl /health` ok,
открыты терминал (крупный шрифт), http://localhost:15433 и http://localhost:9001.

```bash
cd ~/Downloads/campus-wallet && set -a; source .env; set +a
scripts/demo.sh            # шаги 1–8, переход по Enter; scripts/demo.sh 5 — начать с шага 5
```

| Шаг | Время | Что говоришь |
|---|---|---|
| 1 | 1 мин | RUN_ID, коммит/тег, 7 сервисов healthy, 3 ноды в yb_servers |
| 2 | 2 мин | Перевод: блокировка двух строк, проверка баланса, 2 апдейта, transfer, DEBIT+CREDIT, PENDING-квитанция — одна транзакция |
| 3 | 1 мин | Повтор ключа → тот же transfer_id, 200, ledger всё ещё 2 записи |
| 4 | 1 мин | Квитанция детерминирована, original и backup в MinIO, хэши равны |
| 5 | 1 мин | Удаляем original, restore из проверенного бэкапа, cmp совпадает |
| 6 | 1 мин | Убиваем воркер посреди задачи, второй забирает по истёкшему lease, attempts=2 |
| 7 | 2 мин | Останавливаем ноду-лидера ledger-таблета: первый запрос ждёт перевыборов, дальше 201 за ~0.1 с, лидер переехал |
| 8 | 1 мин | down/up — данные на месте, reconciliation ok |

Если что-то пошло не так на демо: покажи сохранённое доказательство из `evidence/final/`
(это и есть смысл сырых логов) и скажи, что именно сломалось.
