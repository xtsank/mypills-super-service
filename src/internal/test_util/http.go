package testutil

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"testing"

	"github.com/stretchr/testify/require"
)

// RequestJSON is shared by HTTP integration and E2E tests. Failure diagnostics
// omit response bodies because authentication responses can contain JWTs.
func RequestJSON(t *testing.T, client *http.Client, method, endpoint, token string, body any, status int, result any) {
	t.Helper()
	var reader io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		require.NoError(t, err)
		reader = bytes.NewReader(encoded)
	}
	request, err := http.NewRequest(method, endpoint, reader)
	require.NoError(t, err)
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	if token != "" {
		request.Header.Set("Authorization", "Bearer "+token)
	}
	response, err := client.Do(request)
	require.NoError(t, err)
	defer response.Body.Close()
	payload, err := io.ReadAll(io.LimitReader(response.Body, 1024*1024))
	require.NoError(t, err)
	var failure struct {
		Code string `json:"code"`
	}
	_ = json.Unmarshal(payload, &failure)
	require.Equalf(t, status, response.StatusCode, "%s %s (%s)", method, endpoint, failure.Code)
	if result != nil && response.StatusCode != http.StatusNoContent {
		require.NoError(t, json.Unmarshal(payload, result), "invalid JSON response for %s", endpoint)
	}
}
