package observability

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"

	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/otel"
)

func TestOTLPExport(t *testing.T) {
	previous := otel.GetTracerProvider()
	t.Cleanup(func() { otel.SetTracerProvider(previous) })
	var payload []byte
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/traces" {
			http.NotFound(w, r)
			return
		}
		var err error
		payload, err = io.ReadAll(r.Body)
		require.NoError(t, err)
		w.Header().Set("Content-Type", "application/x-protobuf")
		w.WriteHeader(http.StatusOK)
	}))
	defer server.Close()
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", server.URL)
	shutdown, err := Init(context.Background(), "ci-trace-check")
	require.NoError(t, err)
	_, span := otel.Tracer("ci").Start(context.Background(), "ci.trace")
	span.End()
	require.NoError(t, shutdown(context.Background()))
	require.NotEmpty(t, payload)
	if path := os.Getenv("LAB6_TRACE_ARTIFACT"); path != "" {
		require.NoError(t, os.WriteFile(path, payload, 0o600))
	}
}
