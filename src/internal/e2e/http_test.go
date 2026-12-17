//go:build e2e || lab5

package e2e_test

import (
	"net/http"
	"testing"

	testutil "github.com/xtsank/mypills-super-service/src/internal/test_util"
)

func postJSON(t *testing.T, client *http.Client, endpoint, token string, body any, status int, result any) {
	t.Helper()
	requestJSON(t, client, http.MethodPost, endpoint, token, body, status, result)
}
func requestJSON(t *testing.T, client *http.Client, method, endpoint, token string, body any, status int, result any) {
	t.Helper()
	testutil.RequestJSON(t, client, method, endpoint, token, body, status, result)
}
