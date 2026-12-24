package db_test

import (
	"context"
	"database/sql"
	"errors"
	"testing"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/mattn/go-sqlite3"
	"github.com/prometheus/client_golang/prometheus"
	dto "github.com/prometheus/client_model/go"
	"github.com/samber/do/v2"
	"github.com/stretchr/testify/require"
	pgdb "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

func TestDatabaseSpansAreChildrenAndExcludeSQLAndValues(t *testing.T) {
	db, _, _ := observed(t)
	previous := otel.GetTracerProvider()
	recorder := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
	otel.SetTracerProvider(provider)
	t.Cleanup(func() { otel.SetTracerProvider(previous); _ = provider.Shutdown(context.Background()) })
	ctx, parent := provider.Tracer("test").Start(context.Background(), "http")
	_, err := db.ExecContext(ctx, "INSERT INTO items(id,value) VALUES (?,?)", 1, "private-value")
	require.NoError(t, err)
	_, err = db.ExecContext(ctx, "INSERT INTO missing VALUES (?)", "private-value")
	require.Error(t, err)
	parent.End()
	spans := recorder.Ended()
	require.Len(t, spans, 3)
	for _, span := range spans[:2] {
		require.Equal(t, parent.SpanContext().SpanID(), span.Parent().SpanID())
		require.NotContains(t, span.Name(), "INSERT")
		require.NotContains(t, span.Attributes(), "private-value")
	}
	require.Equal(t, codes.Error, spans[1].Status().Code)
}

func observed(t *testing.T) (*pgdb.ObservedDB, *sqlx.DB, *prometheus.Registry) {
	t.Helper()
	raw, err := sqlx.Connect("sqlite3", ":memory:")
	require.NoError(t, err)
	raw.SetMaxOpenConns(1)
	t.Cleanup(func() { require.NoError(t, raw.Close()) })
	_, err = raw.Exec("CREATE TABLE items (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
	require.NoError(t, err)
	i := do.New()
	do.ProvideValue(i, raw)
	db, err := pgdb.NewObservedDB(i)
	require.NoError(t, err)
	registry := prometheus.NewRegistry()
	registry.MustRegister(db)
	return db, raw, registry
}

func metric(t *testing.T, registry *prometheus.Registry, name string, labels map[string]string) *dto.Metric {
	t.Helper()
	families, err := registry.Gather()
	require.NoError(t, err)
	for _, family := range families {
		if family.GetName() != name {
			continue
		}
		for _, item := range family.Metric {
			matches := len(item.Label) == len(labels)
			for _, label := range item.Label {
				value, exists := labels[label.GetName()]
				matches = matches && exists && value == label.GetValue()
			}
			if matches {
				return item
			}
		}
	}
	return &dto.Metric{}
}

func assertCount(t *testing.T, registry *prometheus.Registry, mode, operation, outcome string, count uint64) {
	t.Helper()
	labels := map[string]string{"mode": mode, "operation": operation, "outcome": outcome}
	require.Equal(t, float64(count), metric(t, registry, "mypills_db_operations_total", labels).GetCounter().GetValue())
	require.Equal(t, count, metric(t, registry, "mypills_db_operation_duration_seconds", labels).GetHistogram().GetSampleCount())
}

func assertControl(t *testing.T, registry *prometheus.Registry, operation, outcome string, count uint64) {
	t.Helper()
	require.Equal(t, count, metric(t, registry, "mypills_db_transaction_control_duration_seconds",
		map[string]string{"operation": operation, "outcome": outcome}).GetHistogram().GetSampleCount())
}

func TestObservedCallsPreserveResultsAndCountOnce(t *testing.T) {
	db, _, registry := observed(t)
	ctx := context.Background()
	result, err := db.NamedExecContext(ctx, "INSERT INTO items(id,value) VALUES (:id,:value)",
		map[string]any{"id": 1, "value": "first"})
	require.NoError(t, err)
	n, err := result.RowsAffected()
	require.NoError(t, err)
	require.EqualValues(t, 1, n)
	result, err = db.ExecContext(ctx, "UPDATE items SET value=? WHERE id=?", "updated", 1)
	require.NoError(t, err)
	n, err = result.RowsAffected()
	require.NoError(t, err)
	require.EqualValues(t, 1, n)
	var value string
	require.NoError(t, db.GetContext(ctx, &value, "SELECT value FROM items WHERE id=?", 1))
	require.Equal(t, "updated", value)
	var values []string
	require.NoError(t, db.SelectContext(ctx, &values, "SELECT value FROM items"))
	require.Equal(t, []string{"updated"}, values)
	assertCount(t, registry, "write", "named_exec", "success", 1)
	assertCount(t, registry, "write", "exec", "success", 1)
	assertCount(t, registry, "read", "get", "success", 1)
	assertCount(t, registry, "read", "select", "success", 1)
}

func TestObservedErrorsAndEmptyResults(t *testing.T) {
	db, raw, registry := observed(t)
	ctx := context.Background()
	_, err := raw.Exec("INSERT INTO items VALUES (1, 'original')")
	require.NoError(t, err)
	_, err = db.ExecContext(ctx, "INSERT INTO items VALUES (1, 'duplicate')")
	var constraint sqlite3.Error
	require.ErrorAs(t, err, &constraint)
	require.Equal(t, sqlite3.ErrConstraint, constraint.Code)
	_, err = db.NamedExecContext(ctx, "INSERT INTO items VALUES (:id,:value)", map[string]any{"id": 1, "value": "duplicate"})
	require.ErrorAs(t, err, &constraint)
	var value string
	require.ErrorIs(t, db.GetContext(ctx, &value, "SELECT value FROM items WHERE id=99"), sql.ErrNoRows)
	var invalid []struct {
		Missing int `db:"missing"`
	}
	require.Error(t, db.SelectContext(ctx, &invalid, "SELECT value FROM items"))
	var values []string
	require.Error(t, db.SelectContext(ctx, &values, "SELECT value FROM nonexistent_table"))
	assertCount(t, registry, "write", "exec", "error", 1)
	assertCount(t, registry, "write", "named_exec", "error", 1)
	assertCount(t, registry, "read", "get", "success", 1)
	assertCount(t, registry, "read", "select", "error", 2)
}

type waitingScanner struct {
	entered chan struct{}
	release chan struct{}
	value   string
}

func (s *waitingScanner) Scan(value any) error {
	close(s.entered)
	<-s.release
	s.value = value.(string)
	return nil
}

func TestObservedReadIncludesScanning(t *testing.T) {
	db, _, registry := observed(t)
	scanner := &waitingScanner{entered: make(chan struct{}), release: make(chan struct{})}
	done := make(chan error, 1)
	go func() { done <- db.GetContext(context.Background(), scanner, "SELECT 'scanned'") }()
	select {
	case <-scanner.entered:
	case <-time.After(time.Second):
		t.Fatal("query did not reach scanning")
	}
	assertCount(t, registry, "read", "get", "success", 0)
	time.Sleep(10 * time.Millisecond)
	close(scanner.release)
	require.NoError(t, <-done)
	require.Equal(t, "scanned", scanner.value)
	assertCount(t, registry, "read", "get", "success", 1)
	require.GreaterOrEqual(t, metric(t, registry, "mypills_db_operation_duration_seconds",
		map[string]string{"mode": "read", "operation": "get", "outcome": "success"}).GetHistogram().GetSampleSum(), 0.01)
}

func TestObservedReadIncludesPoolWaitAndPreservesCancellation(t *testing.T) {
	db, raw, registry := observed(t)
	conn, err := raw.Connx(context.Background())
	require.NoError(t, err)
	defer conn.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	var value int
	err = db.GetContext(ctx, &value, "SELECT 1")
	require.ErrorIs(t, err, context.DeadlineExceeded)
	assertCount(t, registry, "read", "get", "error", 1)
	require.GreaterOrEqual(t, metric(t, registry, "mypills_db_operation_duration_seconds",
		map[string]string{"mode": "read", "operation": "get", "outcome": "error"}).GetHistogram().GetSampleSum(), 0.03)
}

func TestObservedTransactionAndReturningWrite(t *testing.T) {
	db, raw, registry := observed(t)
	_, err := raw.Exec("CREATE TABLE Cabinets(id TEXT PRIMARY KEY, user_id TEXT, name TEXT, UNIQUE(user_id,name))")
	require.NoError(t, err)
	ctx := context.Background()
	tx, err := db.BeginTxx(ctx, nil)
	require.NoError(t, err)
	var id string
	require.NoError(t, tx.GetContext(ctx, &id, queries.Cabinet.EnsureHome, "cabinet", "owner"))
	require.Equal(t, "cabinet", id)
	_, err = tx.NamedExecContext(ctx, "INSERT INTO items VALUES (:id,:value)", map[string]any{"id": 1, "value": "created"})
	require.NoError(t, err)
	_, err = tx.ExecContext(ctx, "UPDATE items SET value='committed' WHERE id=1")
	require.NoError(t, err)
	var values []string
	require.NoError(t, tx.SelectContext(ctx, &values, "SELECT value FROM items"))
	require.Equal(t, []string{"committed"}, values)
	var value string
	require.NoError(t, tx.GetContext(ctx, &value, "SELECT value FROM items WHERE id=1"))
	require.Equal(t, "committed", value)
	require.NoError(t, tx.Commit())
	require.ErrorIs(t, tx.Rollback(), sql.ErrTxDone)
	require.ErrorIs(t, tx.Commit(), sql.ErrTxDone)
	require.NoError(t, raw.Get(&value, "SELECT value FROM items WHERE id=1"))
	require.Equal(t, "committed", value)
	assertCount(t, registry, "write", "cabinet.EnsureHome", "success", 1)
	assertCount(t, registry, "read", "cabinet.EnsureHome", "success", 0)
	assertCount(t, registry, "write", "named_exec", "success", 1)
	assertCount(t, registry, "write", "exec", "success", 1)
	assertCount(t, registry, "read", "select", "success", 1)
	assertCount(t, registry, "read", "get", "success", 1)
	assertControl(t, registry, "begin", "success", 1)
	assertControl(t, registry, "commit", "success", 1)
	assertControl(t, registry, "rollback", "success", 0)
	assertControl(t, registry, "rollback", "error", 0)
}

func TestObservedRollbackAndFailedBegin(t *testing.T) {
	db, raw, registry := observed(t)
	tx, err := db.BeginTxx(context.Background(), nil)
	require.NoError(t, err)
	_, err = tx.ExecContext(context.Background(), "INSERT INTO items VALUES (1,'rolled back')")
	require.NoError(t, err)
	require.NoError(t, tx.Rollback())
	require.ErrorIs(t, tx.Rollback(), sql.ErrTxDone)
	var count int
	require.NoError(t, raw.Get(&count, "SELECT count(*) FROM items"))
	require.Zero(t, count)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	tx, err = db.BeginTxx(ctx, nil)
	require.True(t, errors.Is(err, context.Canceled))
	require.Nil(t, tx)
	assertCount(t, registry, "write", "exec", "success", 1)
	assertControl(t, registry, "rollback", "success", 1)
	assertControl(t, registry, "begin", "error", 1)
}

func TestObservedLabelsContainOnlyBoundedNames(t *testing.T) {
	db, _, registry := observed(t)
	var value string
	ctx := context.Background()
	const private = "secret-user-00000000-0000-4000-8000-000000000099"
	require.NoError(t, db.GetContext(ctx, &value, "SELECT '"+private+"'"))
	require.NoError(t, db.GetContext(ctx, &value, "SELECT ?", private))
	assertCount(t, registry, "read", "get", "success", 2)
	families, err := registry.Gather()
	require.NoError(t, err)
	for _, family := range families {
		for _, item := range family.Metric {
			for _, label := range item.Label {
				require.NotContains(t, label.GetValue(), private)
				require.NotContains(t, label.GetValue(), "SELECT")
			}
		}
	}
}
