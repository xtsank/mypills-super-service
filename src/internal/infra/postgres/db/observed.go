package db

import (
	"context"
	"database/sql"
	"errors"
	"reflect"
	"strings"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
)

// queryExecutor is implemented by both sqlx.DB and sqlx.Tx. Calling the raw
// implementation once includes pool acquisition, transfer and sqlx scanning,
// without instrumenting the driver's internal calls a second time.
type queryExecutor interface {
	GetContext(context.Context, any, string, ...any) error
	SelectContext(context.Context, any, string, ...any) error
	ExecContext(context.Context, string, ...any) (sql.Result, error)
	NamedExecContext(context.Context, string, any) (sql.Result, error)
}

type measuredExecutor struct {
	raw     queryExecutor
	metrics *operationMetrics
}

// ObservedDB exposes only the repository operations instrumented here. The raw
// sqlx.DB remains available separately for readiness and DBStatsCollector.
type ObservedDB struct {
	measuredExecutor
	db *sqlx.DB
}

type ObservedTx struct {
	measuredExecutor
	tx *sqlx.Tx
}

func NewObservedDB(i do.Injector) (*ObservedDB, error) {
	raw := do.MustInvoke[*sqlx.DB](i)
	metrics := &operationMetrics{
		duration: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "mypills_db_operation_duration_seconds",
			Help: "Duration of repository SQL calls including pool wait and result scanning, in seconds.",
			Buckets: []float64{0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01,
				0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60},
		}, []string{"mode", "operation", "outcome"}),
		count: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "mypills_db_operations_total",
			Help: "Completed repository SQL calls; no-row reads are successful calls.",
		}, []string{"mode", "operation", "outcome"}),
		transactions: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name:    "mypills_db_transaction_control_duration_seconds",
			Help:    "Duration of begin/commit/rollback calls, separately from read/write SQL calls.",
			Buckets: []float64{0.0001, 0.0005, 0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.5, 1, 5, 10, 30, 60},
		}, []string{"operation", "outcome"}),
	}
	return &ObservedDB{measuredExecutor: measuredExecutor{raw: raw, metrics: metrics}, db: raw}, nil
}

func (d *ObservedDB) Describe(ch chan<- *prometheus.Desc) {
	d.metrics.duration.Describe(ch)
	d.metrics.count.Describe(ch)
	d.metrics.transactions.Describe(ch)
}

func (d *ObservedDB) Collect(ch chan<- prometheus.Metric) {
	d.metrics.duration.Collect(ch)
	d.metrics.count.Collect(ch)
	d.metrics.transactions.Collect(ch)
}

func (e *measuredExecutor) GetContext(ctx context.Context, dest any, query string, args ...any) error {
	ctx, span := startDBSpan(ctx, query, "get")
	defer span.End()
	start := time.Now()
	err := e.raw.GetContext(ctx, dest, query, args...)
	finishDBSpan(span, err)
	e.metrics.observe(query, "get", start, err)
	return err
}

func (e *measuredExecutor) SelectContext(ctx context.Context, dest any, query string, args ...any) error {
	ctx, span := startDBSpan(ctx, query, "select")
	defer span.End()
	start := time.Now()
	err := e.raw.SelectContext(ctx, dest, query, args...)
	finishDBSpan(span, err)
	e.metrics.observe(query, "select", start, err)
	return err
}

func (e *measuredExecutor) ExecContext(ctx context.Context, query string, args ...any) (sql.Result, error) {
	ctx, span := startDBSpan(ctx, query, "exec")
	defer span.End()
	start := time.Now()
	result, err := e.raw.ExecContext(ctx, query, args...)
	finishDBSpan(span, err)
	e.metrics.observe(query, "exec", start, err)
	return result, err
}

func (e *measuredExecutor) NamedExecContext(ctx context.Context, query string, arg any) (sql.Result, error) {
	ctx, span := startDBSpan(ctx, query, "named_exec")
	defer span.End()
	start := time.Now()
	result, err := e.raw.NamedExecContext(ctx, query, arg)
	finishDBSpan(span, err)
	e.metrics.observe(query, "named_exec", start, err)
	return result, err
}

func startDBSpan(ctx context.Context, query, fallback string) (context.Context, trace.Span) {
	name := fallback
	if operation, ok := knownOperations[query]; ok {
		name = operation.name
	}
	return otel.Tracer("mypills/db").Start(ctx, "db."+name,
		trace.WithSpanKind(trace.SpanKindClient),
		trace.WithAttributes(attribute.String("db.system.name", "postgresql"), attribute.String("db.operation.name", name)))
}

func finishDBSpan(span trace.Span, err error) {
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		span.SetStatus(codes.Error, "database operation failed")
	}
}

func (d *ObservedDB) BeginTxx(ctx context.Context, opts *sql.TxOptions) (*ObservedTx, error) {
	start := time.Now()
	tx, err := d.db.BeginTxx(ctx, opts)
	d.metrics.control("begin", start, err)
	if err != nil {
		return nil, err
	}
	return &ObservedTx{measuredExecutor: measuredExecutor{raw: tx, metrics: d.metrics}, tx: tx}, nil
}

func (t *ObservedTx) Commit() error {
	start := time.Now()
	err := t.tx.Commit()
	if !errors.Is(err, sql.ErrTxDone) {
		t.metrics.control("commit", start, err)
	}
	return err
}

func (t *ObservedTx) Rollback() error {
	start := time.Now()
	err := t.tx.Rollback()
	// Repositories defer Rollback after Commit; it must not count as another
	// database operation or as a database error. Preserve ErrTxDone for callers.
	if !errors.Is(err, sql.ErrTxDone) {
		t.metrics.control("rollback", start, err)
	}
	return err
}

type operationMetrics struct {
	duration     *prometheus.HistogramVec
	count        *prometheus.CounterVec
	transactions *prometheus.HistogramVec
}

func outcome(err error) string {
	if err == nil || errors.Is(err, sql.ErrNoRows) {
		return "success"
	}
	return "error"
}

func (m *operationMetrics) observe(query, fallback string, start time.Time, err error) {
	operation, found := knownOperations[query]
	if !found {
		// Unknown SQL is grouped under a fixed API name, never its SQL text.
		mode := "write"
		if fallback == "get" || fallback == "select" {
			mode = "read"
		}
		operation = operationInfo{mode: mode, name: fallback}
	}
	result := outcome(err)
	m.duration.WithLabelValues(operation.mode, operation.name, result).Observe(time.Since(start).Seconds())
	m.count.WithLabelValues(operation.mode, operation.name, result).Inc()
}

func (m *operationMetrics) control(operation string, start time.Time, err error) {
	m.transactions.WithLabelValues(operation, outcome(err)).Observe(time.Since(start).Seconds())
}

type operationInfo struct{ mode, name string }

// The allowlist derives names only from the fixed query definitions, not from
// user input, arguments, SQL errors or connection strings. INSERT RETURNING
// remains a write even when executed through GetContext.
var knownOperations = func() map[string]operationInfo {
	operations := map[string]operationInfo{}
	groups := []struct {
		name    string
		queries any
	}{
		{"user", queries.User}, {"medicine", queries.Medicine},
		{"cabinet", queries.Cabinet}, {"cabinet_items", queries.CabinetItems},
		{"legacy_cabinet_item", queries.CabinetItem}, {"restock", queries.Restock},
		{"dictionary", queries.Dictionary},
	}
	for _, group := range groups {
		value := reflect.ValueOf(group.queries)
		for index := 0; index < value.NumField(); index++ {
			query := value.Field(index).String()
			field := value.Type().Field(index).Name
			mode := "write"
			if strings.HasPrefix(strings.ToUpper(strings.TrimSpace(query)), "SELECT") && field != "LockDuplicate" {
				mode = "read"
			}
			if _, exists := operations[query]; !exists {
				operations[query] = operationInfo{mode: mode, name: group.name + "." + field}
			}
		}
	}
	return operations
}()
