// Package interservice provides bounded HTTP calls between application services.
package interservice

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"time"
)

const DefaultTimeout = 3 * time.Second
const maxResponseBytes = 16 << 20

// Client bounds all attempts by one deadline. Only safe reads are retried.
type Client struct {
	HTTP    *http.Client
	Timeout time.Duration
}

// Do sends req and retries a GET or HEAD once on a transport error or a
// transient gateway/service error. The caller must close the returned body.
func (c Client) Do(req *http.Request) (*http.Response, error) {
	timeout := c.Timeout
	if timeout <= 0 {
		timeout = DefaultTimeout
	}
	ctx, cancel := context.WithTimeout(req.Context(), timeout)
	defer cancel()
	client := c.HTTP
	if client == nil {
		client = http.DefaultClient
	}
	attempts := 1
	if isSafeMethod(req.Method) {
		attempts = 2
	}
	for attempt := 0; attempt < attempts; attempt++ {
		response, err := client.Do(req.Clone(ctx))
		if err != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			if attempt+1 == attempts {
				return nil, fmt.Errorf("interservice request: %w", err)
			}
			continue
		}
		if shouldRetry(attempt, attempts, response.StatusCode) {
			_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, 4096))
			_ = response.Body.Close()
			continue
		}
		body, err := readResponse(response)
		if err != nil {
			return nil, err
		}

		response.Body = io.NopCloser(bytes.NewReader(body))
		return response, nil
	}
	return nil, errors.New("interservice request: no attempts")
}

func transientStatus(code int) bool {
	return code == http.StatusBadGateway || code == http.StatusServiceUnavailable || code == http.StatusGatewayTimeout
}

func readResponse(response *http.Response) ([]byte, error) {
	body, err := io.ReadAll(io.LimitReader(response.Body, maxResponseBytes+1))
	_ = response.Body.Close()
	if err != nil {
		return nil, fmt.Errorf("interservice response: %w", err)
	}
	if len(body) > maxResponseBytes {
		return nil, fmt.Errorf("interservice response exceeds %d bytes", maxResponseBytes)
	}
	return body, nil
}

func isSafeMethod(method string) bool { return method == http.MethodGet || method == http.MethodHead }
func shouldRetry(attempt, attempts, code int) bool {
	return attempt+1 < attempts && transientStatus(code)
}
