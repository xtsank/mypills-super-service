//go:build lab5integration

package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync"
	"testing"

	allure "github.com/allure-framework/allure-go/commons/gotest"
	"github.com/google/uuid"
	"github.com/jmoiron/sqlx"
	"github.com/samber/do/v2"
	"github.com/stretchr/testify/require"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
	"github.com/xtsank/mypills-super-service/src/internal/service"
	testutil "github.com/xtsank/mypills-super-service/src/internal/test_util"
	"github.com/xtsank/mypills-super-service/src/internal/test_util/mocks"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/req"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

type authIntegrationFixture struct {
	db     *sqlx.DB
	server *httptest.Server
	sender *mocks.RecordingMailSender
	flow   *authflow.Service
}
type authTestUser struct {
	*req.RegisterUserDto
	ID string
}

func newAuthIntegrationFixture(t *testing.T) *authIntegrationFixture {
	t.Helper()
	if reason := os.Getenv("LAB5_SKIP_REASON"); reason != "" {
		t.Skip(reason)
	}
	require.Equal(t, "mypills_testing_lab5", os.Getenv("DB_NAME"), "Use only the isolated Lab5 database")
	t.Setenv("AUTH_MODE", "lab5")
	t.Setenv("SMTP_HOST", "smtp.gmail.com")
	t.Setenv("SMTP_PORT", "587")
	t.Setenv("SMTP_USERNAME", "integration@example.test")
	t.Setenv("SMTP_PASSWORD", testutil.NewTestPassword())
	t.Setenv("SMTP_FROM", "integration@example.test")
	t.Setenv("SECRET_KEY", testutil.NewTestPassword())
	t.Setenv("LOG_FILE", filepath.Join(t.TempDir(), "app.log"))
	t.Setenv("LOG_LEVEL", "error")
	app := NewApp()
	db := do.MustInvoke[*sqlx.DB](app.i)
	t.Cleanup(func() { require.NoError(t, db.Close()) })
	sender := mocks.NewRecordingMailSender()
	flow := do.MustInvoke[service.IAuthService](app.i).(*service.AuthService).Lab5Flow()
	flow.Sender = sender
	server := httptest.NewServer(app.router)
	t.Cleanup(server.Close)
	return &authIntegrationFixture{db: db, server: server, sender: sender, flow: flow}
}
func authIntegrationLabels() []allure.Option {
	return []allure.Option{allure.WithEpic("MyPills"), allure.WithFeature("Integration"), allure.WithStory("Authentication"), allure.WithParentSuite("MyPills"), allure.WithSuite("Integration"), allure.WithSubSuite("PostgreSQL")}
}
func (f *authIntegrationFixture) request(t *testing.T, method, path, token string, body any, status int, result any) {
	t.Helper()
	testutil.RequestJSON(t, f.server.Client(), method, f.server.URL+path, token, body, status, result)
}
func (f *authIntegrationFixture) newUser(t *testing.T) *authTestUser {
	t.Helper()
	registration := testutil.TechnicalAuthUser("integration@example.test").Build()
	t.Cleanup(func() { testutil.DeleteAuthTestUser(t, f.db, registration.Login) })
	var result res.AuthResDto
	f.request(t, http.MethodPost, "/api/v2/users", "", registration, http.StatusCreated, &result)
	require.True(t, result.Token == "", "Registration must not bypass 2FA")
	require.Equal(t, "login_required", result.Next)
	require.NotNil(t, result.User)
	return &authTestUser{RegisterUserDto: registration, ID: result.User.ID}
}
func (f *authIntegrationFixture) beginLogin(t *testing.T, user *authTestUser, password string, status int) res.AuthResDto {
	t.Helper()
	var result res.AuthResDto
	f.request(t, http.MethodPost, "/api/v2/sessions", "", req.SessionDto{Login: user.Login, Password: password}, status, &result)
	return result
}
func (f *authIntegrationFixture) verify(t *testing.T, challenge string, status int) res.AuthResDto {
	t.Helper()
	var result res.AuthResDto
	f.request(t, http.MethodPost, "/api/v2/sessions/verify", "", map[string]string{"challenge_id": challenge, "code": f.sender.Code(uuid.MustParse(challenge))}, status, &result)
	return result
}
func (f *authIntegrationFixture) changePassword(t *testing.T, grant, password string) {
	t.Helper()
	f.request(t, http.MethodPost, "/api/v2/password-change", "", map[string]string{"challenge_id": grant, "password": password}, http.StatusNoContent, nil)
}
func (f *authIntegrationFixture) profile(t *testing.T, token string, status int) {
	t.Helper()
	f.request(t, http.MethodGet, "/api/v2/users/me", token, nil, status, nil)
}
func (f *authIntegrationFixture) blockUser(t *testing.T, user *authTestUser) {
	t.Helper()
	for attempt := 1; attempt <= 5; attempt++ {
		status := http.StatusUnauthorized
		if attempt == 5 {
			status = http.StatusLocked
		}
		f.beginLogin(t, user, user.Password+"wrong", status)
	}
}
func (f *authIntegrationFixture) recovery(t *testing.T, user *authTestUser) res.AuthResDto {
	t.Helper()
	var result res.AuthResDto
	f.request(t, http.MethodPost, "/api/v2/password-recovery", "", map[string]string{"login": user.Login}, http.StatusOK, &result)
	return result
}
func (f *authIntegrationFixture) challengeCount(t *testing.T, user *authTestUser) int {
	t.Helper()
	var count int
	require.NoError(t, f.db.Get(&count, `SELECT count(*) FROM auth_challenges WHERE user_id=$1`, user.ID))
	return count
}
func (f *authIntegrationFixture) verifyConcurrently(t *testing.T, challenge string) []error {
	t.Helper()
	id := uuid.MustParse(challenge)
	owner, err := f.flow.Store.Owner(context.Background(), id)
	require.NoError(t, err)
	var wg sync.WaitGroup
	results := make([]error, 2)
	for i := range results {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, results[i] = f.flow.Verify(context.Background(), id, f.sender.Code(id), owner)
		}()
	}
	wg.Wait()
	return results
}
