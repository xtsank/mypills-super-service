.PHONY: build run swag test-classic test-london test test-all test-unit test-unit-go test-integration test-integration-run test-integration-go test-integration-skipped test-e2e test-e2e-run test-e2e-go test-e2e-skipped test-offline coverage-branch install-gocove install-allure allure-generate allure-single-file allure-report allure-open test-clean clean docker-db log make_admin psql-users

login=admin111

WEB4_BASE_URL ?= http://127.0.0.1:8088
WEB5_BASE_URL ?= http://127.0.0.1:8088
WEB5_PROJECT ?=

DB_USER ?= user
DB_PASSWORD ?= password
DB_NAME ?= mypills

TEST_PACKAGES = ./src/internal/service
TEST_COVERPKG = ./src/internal/service,./src/internal/infra/postgres/repository
TEST_FLAGS = -v -count=1 -shuffle=on
ALLURE_RESULTS_DIR = $(CURDIR)/allure-results
ALLURE_REPORT_DIR = $(CURDIR)/allure-report
ALLURE_HISTORY_DIR = $(CURDIR)/allure-history-v2
ALLURE_SINGLE_FILE_DIR = $(CURDIR)/.allure-single-file
ALLURE_SINGLE_FILE = $(CURDIR)/allure-report.html
LEGACY_ALLURE_RESULTS_DIR = $(CURDIR)/src/internal/service/allure-results
COVERAGE_PROFILE = $(CURDIR)/coverage.out
GOCOVE_META_DIR = $(CURDIR)/.gocove
GOCOVE_CACHE_BASE = $(CURDIR)/.tools/gocove-cache
SCANNER_WORK_DIR = $(CURDIR)/.scannerwork
BUILD_DIR = $(CURDIR)/build
BIN_DIR = $(CURDIR)/bin
FRONTEND_DIST_DIR = $(CURDIR)/gui/dist
FRONTEND_VITE_CACHE_DIR = $(CURDIR)/gui/.vite
FRONTEND_TSC_BUILD_INFO = $(CURDIR)/gui/tsconfig.tsbuildinfo
FRONTEND_NODE_TSC_BUILD_INFO = $(CURDIR)/gui/tsconfig.node.tsbuildinfo
GO_BIN = $(or $(shell go env GOBIN),$(shell go env GOPATH)/bin)
GOCOVE ?= $(GO_BIN)/gocove
GOCOVE_VERSION = v0.0.0-20260427173940-a0dceb9dadca
ALLURE_CLI ?= $(CURDIR)/node_modules/.bin/allure

build: swag
	@export DB_HOST=localhost; go build -o build/mypills-app ./src/cmd/app/main.go ./src/cmd/app/app.go

swag:
	swag init -q -g src/cmd/app/main.go -o docs/swagger --parseDependency --parseInternal --useStructName

run: swag build
	./build/mypills-app

PROFILE ?= full

.PHONY: bench-lab3 bench-lab3-report
bench-lab3:
	@sh scripts/bench-lab3.sh "$(PROFILE)"

bench-lab3-report:
	@sh scripts/bench-lab3-report.sh "$(RUN_ID)"

MONITORING_PORT ?= 3000

.PHONY: monitoring-up monitoring-down
monitoring-up:
	@python3 scripts/monitoring.py up --port "$(MONITORING_PORT)" --lab3-project "$(LAB3_PROJECT)" --lab4-project "$(LAB4_PROJECT)" --lab5-project "$(LAB5_PROJECT)"

monitoring-down:
	@python3 scripts/monitoring.py down

.PHONY: check-web4
check-web4:
	@python3 scripts/check_web4.py --base "$(WEB4_BASE_URL)"

.PHONY: check-web5
check-web5:
	@python3 scripts/check_web5.py --base "$(WEB5_BASE_URL)" --project "$(WEB5_PROJECT)"

.PHONY: web5-history
web5-history:
	@python3 scripts/web5-history.py

.PHONY: load-web5
load-web5:
	@WEB5_PROJECT="$(WEB5_PROJECT)" WARMUP_SECONDS="$(WARMUP_SECONDS)" MEASURE_SECONDS="$(MEASURE_SECONDS)" sh scripts/load-web5.sh

test-classic: install-allure test-clean
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	@status=0; ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test $(TEST_FLAGS) -run '^TestClassic_' ./src/internal/service || status=$$?; $(MAKE) allure-generate || exit $$?; exit $$status

test-london: install-allure test-clean
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	@status=0; ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test $(TEST_FLAGS) -run '^TestLondon_' ./src/internal/service || status=$$?; $(MAKE) allure-generate || exit $$?; exit $$status

test: install-allure test-clean
	@status=0; \
	if $(MAKE) test-unit-go; then \
		if $(MAKE) test-integration-run; then \
			$(MAKE) test-e2e-run || status=$$?; \
		else \
			status=$$?; \
			$(MAKE) test-e2e-skipped || status=1; \
		fi; \
	else \
		status=$$?; \
		$(MAKE) test-integration-skipped || status=1; \
		$(MAKE) test-e2e-skipped || status=1; \
	fi; \
	$(MAKE) allure-generate || exit $$?; \
	exit $$status

test-all: test

test-unit: install-allure test-clean
	@status=0; $(MAKE) test-unit-go || status=$$?; $(MAKE) allure-generate || exit $$?; exit $$status
	go tool cover -func="$(COVERAGE_PROFILE)"
	go run ./scripts/line-coverage.go "$(COVERAGE_PROFILE)"

test-unit-go:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test $(TEST_FLAGS) -covermode=count -coverpkg=$(TEST_COVERPKG) -coverprofile="$(COVERAGE_PROFILE)" $(TEST_PACKAGES)

test-integration: install-allure test-clean
	@status=0; $(MAKE) test-integration-run || status=$$?; $(MAKE) allure-generate || exit $$?; exit $$status

test-integration-run:
	@status=0; ./scripts/test-ci-docker.sh ./scripts/test-stand.sh run docker compose -p "mypills-lab2-$${TEST_RUN_ID:-test}" -f docker-compose.test.yaml run --rm --no-deps test-runner make test-integration-go || status=$$?; ./scripts/test-ci-docker.sh ./scripts/test-stand.sh down || status=1; exit $$status

test-integration-go:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test -tags=integration -v -count=1 -shuffle=on -timeout=60s ./src/internal/integration

test-integration-skipped:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	LAB2_SKIP_REASON="Предыдущий этап тестирования завершился ошибкой" ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test -tags=integration -v -count=1 ./src/internal/integration

test-e2e: install-allure test-clean
	@status=0; $(MAKE) test-e2e-run || status=$$?; $(MAKE) allure-generate || exit $$?; exit $$status

test-e2e-run:
	@status=0; TEST_SEED_FILE=e2e_seed.sql ./scripts/test-ci-docker.sh ./scripts/test-stand.sh run docker compose -p "mypills-lab2-$${TEST_RUN_ID:-test}" -f docker-compose.test.yaml run --rm --no-deps test-runner make test-e2e-go || status=$$?; TEST_SEED_FILE=e2e_seed.sql ./scripts/test-ci-docker.sh ./scripts/test-stand.sh down || status=1; exit $$status

test-e2e-go:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test -tags=e2e -v -count=1 -timeout=60s ./src/internal/e2e

test-e2e-skipped:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	LAB2_SKIP_REASON="Предыдущий этап тестирования завершился ошибкой" ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test -tags=e2e -v -count=1 ./src/internal/e2e

test-offline: install-allure test-clean
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	@status=0; GOPROXY=off ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test $(TEST_FLAGS) -covermode=count -coverpkg=$(TEST_COVERPKG) -coverprofile="$(COVERAGE_PROFILE)" $(TEST_PACKAGES) || status=$$?; $(MAKE) allure-generate || exit $$?; exit $$status
	go tool cover -func="$(COVERAGE_PROFILE)"
	go run ./scripts/line-coverage.go "$(COVERAGE_PROFILE)"

coverage-branch:
	@command -v "$(GOCOVE)" >/dev/null || { echo "gocove не найден: выполните make install-gocove"; exit 1; }
	@rm -rf -- "$(GOCOVE_META_DIR)"
	@mkdir -p "$(GOCOVE_META_DIR)"
	GOCOVE_CACHE_BASE="$(GOCOVE_CACHE_BASE)" GOCOVE_META_DIR="$(GOCOVE_META_DIR)" ALLURE_RESULTS_DIR="$(GOCOVE_META_DIR)/allure-results" "$(GOCOVE)" test -a $(TEST_PACKAGES)
	"$(GOCOVE)" report --meta-dir="$(GOCOVE_META_DIR)"

install-gocove:
	go install github.com/srvgit/gocove/cmd/gocove@$(GOCOVE_VERSION)

install-allure:
	@test -x "$(ALLURE_CLI)" || npm ci

allure-generate:
	@test -d "$(ALLURE_RESULTS_DIR)" || { echo "Результаты Allure не найдены: сначала выполните тесты"; exit 1; }
	@printf 'Go=%s\nOS=%s\nArchitecture=%s\n' "$$(go env GOVERSION)" "$$(go env GOOS)" "$$(go env GOARCH)" > "$(ALLURE_RESULTS_DIR)/environment.properties"
	@test -f "$(ALLURE_RESULTS_DIR)/executor.json" || printf '%s\n' '{"name":"go test","buildName":"MyPills tests"}' > "$(ALLURE_RESULTS_DIR)/executor.json"
	@if test -d "$(ALLURE_HISTORY_DIR)"; then node scripts/fix-allure-duration-trend.mjs history "$(ALLURE_HISTORY_DIR)" && cp -a "$(ALLURE_HISTORY_DIR)" "$(ALLURE_RESULTS_DIR)/history"; fi
	$(ALLURE_CLI) generate "$(ALLURE_RESULTS_DIR)" --clean --output "$(ALLURE_REPORT_DIR)" --lang ru --name "MyPills tests"
	@node scripts/fix-allure-duration-trend.mjs report "$(ALLURE_REPORT_DIR)"
	@mkdir -p "$(ALLURE_HISTORY_DIR)"
	@cp -a "$(ALLURE_REPORT_DIR)/history/." "$(ALLURE_HISTORY_DIR)/"

allure-single-file:
	@test -d "$(ALLURE_RESULTS_DIR)" || { echo "Результаты Allure не найдены: сначала выполните тесты"; exit 1; }
	$(ALLURE_CLI) generate "$(ALLURE_RESULTS_DIR)" --clean --single-file --output "$(ALLURE_SINGLE_FILE_DIR)" --lang ru --name "MyPills tests"
	@node scripts/fix-allure-duration-trend.mjs single-file "$(ALLURE_SINGLE_FILE_DIR)/index.html"
	@cp "$(ALLURE_SINGLE_FILE_DIR)/index.html" "$(ALLURE_SINGLE_FILE)"

allure-report:
	@test -f "$(ALLURE_REPORT_DIR)/index.html" || { echo "Отчёт Allure не найден: сначала выполните make test"; exit 1; }

allure-open: allure-report
	$(ALLURE_CLI) open "$(ALLURE_REPORT_DIR)"

test-clean:
	@rm -rf -- "$(ALLURE_RESULTS_DIR)" "$(ALLURE_REPORT_DIR)" "$(ALLURE_SINGLE_FILE_DIR)" "$(GOCOVE_META_DIR)" "$(LEGACY_ALLURE_RESULTS_DIR)" "$(SCANNER_WORK_DIR)"
	@rm -f -- "$(ALLURE_SINGLE_FILE)"
	@rm -f -- "$(COVERAGE_PROFILE)" "$(CURDIR)/coverage.html"

clean: test-clean
	@rm -rf -- "$(BUILD_DIR)" "$(BIN_DIR)" "$(FRONTEND_DIST_DIR)" "$(FRONTEND_VITE_CACHE_DIR)"
	@rm -f -- "$(FRONTEND_TSC_BUILD_INFO)" "$(FRONTEND_NODE_TSC_BUILD_INFO)"

docker-db:
	docker compose exec db sh -c 'exec psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

log:
	tail -n 200 -f "logs/app.log"

make_admin:
	./scripts/make_admin.sh $(login)

psql-users:
	sudo docker compose exec -T db psql -U $(DB_USER) -d $(DB_NAME) -c "select id, login, email from users limit 20;"

# Isolated performance stand; values are passed as environment, never interpolated into shell code.
REPEAT ?= 1
.PHONY: lab4-check lab4-build lab4-run lab4-analyze lab4-report lab4-clean lab4-test
lab4-run: export LAB4_PROFILE = $(PROFILE)
lab4-run: export LAB4_REPEAT = $(REPEAT)
lab4-run lab4-analyze lab4-clean: export LAB4_RUN = $(RUN)
lab4-check:
	@python3 scripts/lab4-run.py check
lab4-build:
	@python3 scripts/lab4-run.py build
lab4-run:
	@python3 scripts/lab4-run.py run
lab4-analyze:
	@python3 scripts/lab4-run.py analyze --run "$$LAB4_RUN"
lab4-report:
	@python3 scripts/lab4-run.py report
lab4-clean:
	@python3 scripts/lab4-run.py clean --run "$$LAB4_RUN"
lab4-test:
	@python3 -m unittest discover -s scripts/lab4lib/tests -v
	@node --test lab4/tests/*.test.js

.PHONY: testing-lab5-check testing-lab5-up testing-lab5-gui testing-lab5-test testing-lab5-report testing-lab5-down testing-lab5-clean
# Distinct names: lab5-* belongs to WebLab5, testing-lab5-* to authentication BDD.
testing-lab5-check:
	@python3 scripts/testing-lab5.py check
testing-lab5-up:
	@python3 scripts/testing-lab5.py up
testing-lab5-gui:
	@python3 scripts/testing-lab5.py gui
testing-lab5-test:
	@python3 scripts/testing-lab5.py test
testing-lab5-report:
	@python3 scripts/testing-lab5.py report
testing-lab5-down:
	@python3 scripts/testing-lab5.py down
testing-lab5-clean:
	@python3 scripts/testing-lab5.py clean
.PHONY: testing-lab5-local-check
testing-lab5-local-check:
	@python3 scripts/check-testing-lab5.py

.PHONY: test-auth-integration-skipped test-auth-e2e-skipped
test-auth-integration-skipped:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	LAB5_SKIP_REASON="Предыдущий этап тестирования завершился ошибкой" ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test -tags=lab5integration -v -count=1 ./src/cmd/app

test-auth-e2e-skipped:
	@mkdir -p "$(ALLURE_RESULTS_DIR)"
	LAB5_SKIP_REASON="Предыдущий этап тестирования завершился ошибкой" ALLURE_RESULTS_DIR="$(ALLURE_RESULTS_DIR)" go test -tags=lab5 -v -count=1 ./src/internal/e2e

.PHONY: web6-up web6-down web6-check web6-check-full
WEB6_PROJECT ?= mypills-web6-v2
WEB6_BASE_URL ?= http://127.0.0.1:18086
export WEB6_PROJECT WEB6_BASE_URL
web6-up:
	docker compose -p "$$WEB6_PROJECT" -f docker-compose.lab6.yaml build users-normal-writer gui mirror-gui
	docker compose -p "$$WEB6_PROJECT" -f docker-compose.lab6.yaml up -d --no-build
web6-down:
	docker compose -p "$$WEB6_PROJECT" -f docker-compose.lab6.yaml down
web6-check:
	python3 scripts/check_web6.py --project "$$WEB6_PROJECT" --base "$$WEB6_BASE_URL"
web6-check-full:
	go test ./...
	docker compose -p "$$WEB6_PROJECT" -f docker-compose.lab6.yaml config --quiet
	docker compose -p "$$WEB6_PROJECT" -f docker-compose.lab6.yaml exec -T gateway nginx -t
	python3 scripts/check_web6.py --project "$$WEB6_PROJECT" --base "$$WEB6_BASE_URL" --readers --admin --failure --replica-lag
	python3 scripts/check_web6_observability.py --base "$$WEB6_BASE_URL"

.PHONY: quality install-hooks
quality:
	@sh scripts/quality/run.sh

install-hooks:
	@sh scripts/install-hooks.sh
