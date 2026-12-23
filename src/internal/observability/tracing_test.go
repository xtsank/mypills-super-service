package observability

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

func TestIncomingTraceIsContinued(t *testing.T) {
	gin.SetMode(gin.TestMode)
	oldProvider := otel.GetTracerProvider()
	oldProp := otel.GetTextMapPropagator()
	recorder := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
	otel.SetTracerProvider(provider)
	otel.SetTextMapPropagator(propagation.TraceContext{})
	defer func() { otel.SetTracerProvider(oldProvider); otel.SetTextMapPropagator(oldProp) }()
	r := gin.New()
	r.Use(Middleware())
	r.GET("/test", func(c *gin.Context) { c.Status(http.StatusOK) })
	request := httptest.NewRequest(http.MethodGet, "/test", nil)
	request.Header.Set("traceparent", "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01")
	response := httptest.NewRecorder()
	r.ServeHTTP(response, request)
	if got := response.Header().Get("X-Trace-ID"); got != "0123456789abcdef0123456789abcdef" {
		t.Fatalf("trace id %q", got)
	}
	spans := recorder.Ended()
	if len(spans) != 1 || spans[0].Parent().SpanID().String() != "0123456789abcdef" {
		t.Fatal("upstream parent not propagated")
	}
}
