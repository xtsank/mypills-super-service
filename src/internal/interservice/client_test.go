package interservice

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestRetriesOnlySafeRead(t *testing.T) {
	for _, method := range []string{http.MethodGet, http.MethodPost} {
		t.Run(method, func(t *testing.T) {
			var calls atomic.Int32
			client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
				status, body := http.StatusOK, "ok"
				if calls.Add(1) == 1 {
					status, body = http.StatusServiceUnavailable, "unavailable"
				}
				return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body)), Header: make(http.Header)}, nil
			})}
			req, _ := http.NewRequest(method, "http://example.test/", nil)
			resp, err := (Client{HTTP: client}).Do(req)
			if err != nil {
				t.Fatal(err)
			}
			defer resp.Body.Close()
			want := int32(1)
			if method == http.MethodGet {
				want = 2
			}
			if calls.Load() != want {
				t.Fatalf("calls = %d, want %d", calls.Load(), want)
			}
			if method == http.MethodGet {
				body, err := io.ReadAll(resp.Body)
				if err != nil || string(body) != "ok" {
					t.Fatalf("body = %q, err = %v", body, err)
				}
			}
		})
	}
}

func TestDeadlineCoversAllAttempts(t *testing.T) {
	client := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) { <-r.Context().Done(); return nil, r.Context().Err() })}
	req, _ := http.NewRequest(http.MethodGet, "http://example.test/", nil)
	_, err := (Client{HTTP: client, Timeout: 40 * time.Millisecond}).Do(req)
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("got %v, want deadline exceeded", err)
	}
}
