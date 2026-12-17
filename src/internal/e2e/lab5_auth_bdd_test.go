//go:build lab5

package e2e_test

import (
	"context"
	"embed"
	"net/http"
	"os"
	"testing"
	"time"

	allure "github.com/allure-framework/allure-go/commons/gotest"
	"github.com/cucumber/godog"
	"github.com/jmoiron/sqlx"
	"github.com/stretchr/testify/require"
	testutil "github.com/xtsank/mypills-super-service/src/internal/test_util"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/req"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

//go:embed features/*.feature
var authFeatures embed.FS

func TestE2E_EmailTwoFactorAuthentication(t *testing.T) {
	runAuthScenario(t, "@two_factor", "Двухфакторная аутентификация")
}
func TestE2E_LoginAttemptLimit(t *testing.T) {
	runAuthScenario(t, "@lockout", "Ограничение количества попыток")
}
func TestE2E_RecoveryAfterLockout(t *testing.T) {
	runAuthScenario(t, "@recovery", "Восстановление после блокировки")
}
func TestE2E_PlannedPasswordChange(t *testing.T) {
	runAuthScenario(t, "@rotation", "Плановая смена пароля")
}

// One Go test and one Allure result per Gherkin scenario, as in the older E2E.
// Godog runs with concurrency=1 and without child testing.T subtests, so require
// and deferred cleanup execute in this test's own goroutine.
func runAuthScenario(t *testing.T, tag, name string) {
	t.Helper()
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName(name)
		if reason := os.Getenv("LAB5_SKIP_REASON"); reason != "" {
			t.Skip(reason)
		}
		var db *sqlx.DB
		s := &authScenario{t: t, client: &http.Client{Timeout: 30 * time.Second}, baseURL: os.Getenv("E2E_BASE_URL")}
		a.Step("Arrange: проверить настройки и подключить отдельную БД ЛР5", func(_ *allure.Context) {
			for _, key := range []string{"E2E_BASE_URL", "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM", "IMAP_HOST", "IMAP_PORT", "IMAP_USERNAME", "IMAP_PASSWORD", "IMAP_MAILBOX", "E2E_EMAIL"} {
				require.NotEmpty(t, os.Getenv(key), "Заполните %s в .env", key)
			}
			db = testutil.OpenAuthTestDB(t)
			s.db = db
			var settings struct {
				Email2FA bool `json:"email_2fa"`
			}
			s.request(http.MethodGet, "/auth/settings", "", nil, http.StatusOK, &settings)
			require.True(t, settings.Email2FA, "Приложение должно работать в AUTH_MODE=lab5")
		})
		defer a.Step("Cleanup: удалить технического пользователя", func(_ *allure.Context) {
			if s.account != nil {
				testutil.DeleteAuthTestUser(t, db, s.account.Login)
			}
		})
		suite := godog.TestSuite{
			Name: "lab5", ScenarioInitializer: func(sc *godog.ScenarioContext) { s.registerSteps(sc, a) },
			Options: &godog.Options{Format: "pretty", Paths: []string{"features"}, FS: authFeatures, Tags: tag, Strict: true, Concurrency: 1},
		}
		parsed, err := suite.RetrieveFeatures()
		require.NoError(t, err)
		scenarioCount := 0
		for _, feature := range parsed {
			scenarioCount += len(feature.Pickles)
		}
		require.Equal(t, 1, scenarioCount, "Для Go-теста должен быть выбран один BDD-сценарий")
		require.Zero(t, suite.Run(), "BDD-сценарий завершился ошибкой")
	}, allure.WithEpic("MyPills"), allure.WithFeature("E2E"), allure.WithStory("Authentication"),
		allure.WithParentSuite("MyPills"), allure.WithSuite("E2E"), allure.WithSubSuite("HTTP API"), allure.WithLabel("framework", "Godog"))
}

type authScenario struct {
	t           *testing.T
	db          *sqlx.DB
	client      *http.Client
	baseURL     string
	account     *req.RegisterUserDto
	newPassword string
	challengeID string
	token       string
	next        string
	userID      string
}

func (s *authScenario) request(method, path, token string, body any, status int, result any) {
	s.t.Helper()
	requestJSON(s.t, s.client, method, s.baseURL+"/api/v2"+path, token, body, status, result)
}
func (s *authScenario) createUser() {
	s.t.Helper()
	s.account = testutil.TechnicalAuthUser(os.Getenv("E2E_EMAIL")).Build()
	s.newPassword = testutil.NewTestPassword()
	var result res.AuthResDto
	s.request(http.MethodPost, "/users", "", s.account, http.StatusCreated, &result)
	require.True(s.t, result.Token == "", "Регистрация не должна выдавать доступ до второго фактора")
	require.NotNil(s.t, result.User)
	s.userID = result.User.ID
	require.NotEmpty(s.t, s.userID)
}
func (s *authScenario) startLogin(password string, status int) {
	s.t.Helper()
	var result res.AuthResDto
	s.request(http.MethodPost, "/sessions", "", req.SessionDto{Login: s.account.Login, Password: password}, status, &result)
	if status != http.StatusOK {
		return
	}
	require.True(s.t, result.Token == "", "Пароль без кода не должен давать доступ")
	require.NotEmpty(s.t, result.ChallengeID)
	require.Equal(s.t, "code_required", result.Next)
	s.challengeID, s.next = result.ChallengeID, result.Next
}
func (s *authScenario) blockUser() {
	s.t.Helper()
	for attempt := 1; attempt <= 5; attempt++ {
		status := http.StatusUnauthorized
		if attempt == 5 {
			status = http.StatusLocked
		}
		s.startLogin(s.account.Password+"wrong", status)
	}
}
func (s *authScenario) verifyEmail() {
	s.t.Helper()
	code, err := emailCode(context.Background(), s.challengeID)
	require.NoError(s.t, err)
	var result res.AuthResDto
	s.request(http.MethodPost, "/sessions/verify", "", map[string]string{"challenge_id": s.challengeID, "code": code}, http.StatusOK, &result)
	s.token, s.next = result.Token, result.Next
	if result.Next == "password_change_required" {
		require.True(s.t, result.Token == "", "Разрешение смены пароля не даёт полного доступа")
		require.NotEmpty(s.t, result.ChallengeID)
		s.challengeID = result.ChallengeID
	} else {
		require.NotEmpty(s.t, result.Token)
	}
}
func (s *authScenario) recover() {
	s.t.Helper()
	var result res.AuthResDto
	s.request(http.MethodPost, "/password-recovery", "", map[string]string{"login": s.account.Login}, http.StatusOK, &result)
	require.NotEmpty(s.t, result.ChallengeID)
	s.challengeID = result.ChallengeID
}
func (s *authScenario) changePassword() {
	s.t.Helper()
	require.Equal(s.t, "password_change_required", s.next)
	s.request(http.MethodPost, "/password-change", "", map[string]string{"challenge_id": s.challengeID, "password": s.newPassword}, http.StatusNoContent, nil)
}

func (s *authScenario) registerSteps(sc *godog.ScenarioContext, a *allure.Context) {
	// The Gherkin steps are executed by Godog; Allure uses the project's existing
	// Arrange / Act / Assert style and the same requestJSON / require helpers.
	step := func(pattern, name string, action func()) {
		sc.Step(pattern, func() { a.Step(name, func(_ *allure.Context) { action() }) })
	}
	step(`^создан временный пользователь$`, "Arrange: зарегистрировать технического пользователя", s.createUser)
	step(`^пользователь вводит правильный пароль$`, "Act: начать вход с правильным паролем", func() { s.startLogin(s.account.Password, http.StatusOK) })
	step(`^без кода доступ закрыт$`, "Assert: без второго фактора профиль недоступен", func() { s.request(http.MethodGet, "/users/me", s.challengeID, nil, http.StatusUnauthorized, nil) })
	step(`^неверный код не даёт доступа$`, "Assert: неправильный email-код отклонён", func() {
		code, err := emailCode(context.Background(), s.challengeID)
		require.NoError(s.t, err)
		wrong := "0" + code[1:]
		if code[0] == '0' {
			wrong = "1" + code[1:]
		}
		s.request(http.MethodPost, "/sessions/verify", "", map[string]string{"challenge_id": s.challengeID, "code": wrong}, http.StatusUnauthorized, nil)
		s.request(http.MethodGet, "/users/me", s.challengeID, nil, http.StatusUnauthorized, nil)
	})
	step(`^пользователь подтверждает код из письма$`, "Act: подтвердить код из настоящего письма", s.verifyEmail)
	step(`^защищённый ресурс доступен$`, "Assert: профиль доступен авторизованному пользователю", func() {
		require.NotEmpty(s.t, s.token)
		var profile res.ProfileResDto
		s.request(http.MethodGet, "/users/me", s.token, nil, http.StatusOK, &profile)
		require.Equal(s.t, s.userID, profile.ID)
	})
	step(`^пользователь пять раз вводит неверный пароль$`, "Act: выполнить пять неудачных попыток входа", s.blockUser)
	step(`^вход заблокирован даже с правильным паролем$`, "Assert: после лимита правильный пароль не даёт войти", func() { s.startLogin(s.account.Password, http.StatusLocked) })
	step(`^пользователь заблокирован после пяти ошибок$`, "Arrange: заблокировать пользователя пятью ошибками", s.blockUser)
	step(`^пользователь запрашивает восстановление$`, "Act: запросить восстановление по почте", s.recover)
	step(`^пользователь устанавливает новый пароль$`, "Act: установить новый пароль", s.changePassword)
	step(`^старый пароль не работает$`, "Assert: прежний пароль больше не подходит", func() { s.startLogin(s.account.Password, http.StatusUnauthorized) })
	step(`^пользователь входит с новым паролем и кодом$`, "Act: войти с новым паролем и email-кодом", func() { s.startLogin(s.newPassword, http.StatusOK); s.verifyEmail() })
	step(`^срок действия пароля истёк$`, "Arrange: подготовить просроченный пароль в тестовой БД", func() {
		testutil.ExpireAuthPassword(s.t, s.db, s.userID)
	})
	step(`^до смены пароля доступ закрыт$`, "Assert: до плановой смены профиль недоступен", func() {
		require.Equal(s.t, "password_change_required", s.next)
		require.True(s.t, s.token == "", "Просроченный пароль не должен давать полный доступ")
		s.request(http.MethodGet, "/users/me", s.challengeID, nil, http.StatusUnauthorized, nil)
	})
}
