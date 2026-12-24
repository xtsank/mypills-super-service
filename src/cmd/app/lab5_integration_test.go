//go:build lab5integration

package main

import (
	"errors"
	"net/http"
	"testing"

	allure "github.com/allure-framework/allure-go/commons/gotest"
	"github.com/stretchr/testify/require"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
	testutil "github.com/xtsank/mypills-super-service/src/internal/test_util"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/req"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

// Local integration checks use real PostgreSQL and a recording mail sender.
// The four BDD E2E scenarios are in internal/e2e and always use Gmail.
func TestIntegration_Auth_TwoFactorProtectsAllRoutes(t *testing.T) {
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName("Второй фактор обязателен для всех маршрутов входа")
		var fixture *authIntegrationFixture
		var user *authTestUser
		a.Step("Arrange", func(_ *allure.Context) { fixture = newAuthIntegrationFixture(t); user = fixture.newUser(t) })
		var pending, session res.AuthResDto
		a.Step("Act", func(_ *allure.Context) {
			pending = fixture.beginLogin(t, user, user.Password, http.StatusOK)
			fixture.profile(t, pending.ChallengeID, http.StatusUnauthorized)
			fixture.request(t, http.MethodPost, "/api/v2/sessions/verify", "", map[string]string{"challenge_id": pending.ChallengeID, "code": "bad"}, http.StatusUnauthorized, nil)
			session = fixture.verify(t, pending.ChallengeID, http.StatusOK)
		})
		a.Step("Assert", func(_ *allure.Context) {
			require.True(t, pending.Token == "")
			require.NotEmpty(t, pending.ChallengeID)
			require.NotEmpty(t, session.Token)
			fixture.profile(t, session.Token, http.StatusOK)
			fixture.verify(t, pending.ChallengeID, http.StatusUnauthorized)
			fixture.request(t, http.MethodPost, "/api/v1/auth/login", "", req.SessionDto{Login: user.Login, Password: user.Password}, http.StatusTooManyRequests, nil)
			fixture.request(t, http.MethodPatch, "/api/v2/users/me", session.Token, map[string]string{"email": "other@example.test"}, http.StatusForbidden, nil)
		})
	}, authIntegrationLabels()...)
}

func TestIntegration_Auth_RecoveryUnlocksAndRevokesSessions(t *testing.T) {
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName("Восстановление снимает блокировку и отзывает старые сеансы")
		var fixture *authIntegrationFixture
		var user *authTestUser
		var previous res.AuthResDto
		newPassword := testutil.NewTestPassword()
		a.Step("Arrange", func(_ *allure.Context) {
			fixture = newAuthIntegrationFixture(t)
			user = fixture.newUser(t)
			pending := fixture.beginLogin(t, user, user.Password, http.StatusOK)
			previous = fixture.verify(t, pending.ChallengeID, http.StatusOK)
			fixture.blockUser(t, user)
		})
		a.Step("Act", func(_ *allure.Context) {
			fixture.beginLogin(t, user, user.Password, http.StatusLocked)
			recovery := fixture.recovery(t, user)
			grant := fixture.verify(t, recovery.ChallengeID, http.StatusOK)
			require.Equal(t, "password_change_required", grant.Next)
			require.True(t, grant.Token == "")
			fixture.profile(t, grant.ChallengeID, http.StatusUnauthorized)
			fixture.changePassword(t, grant.ChallengeID, newPassword)
		})
		a.Step("Assert", func(_ *allure.Context) {
			fixture.profile(t, previous.Token, http.StatusUnauthorized)
			fixture.beginLogin(t, user, user.Password, http.StatusUnauthorized)
			pending := fixture.beginLogin(t, user, newPassword, http.StatusOK)
			session := fixture.verify(t, pending.ChallengeID, http.StatusOK)
			fixture.profile(t, session.Token, http.StatusOK)
		})
	}, authIntegrationLabels()...)
}

func TestIntegration_Auth_ExpiredPasswordRestrictsAccess(t *testing.T) {
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName("Просроченный пароль разрешает только установку нового пароля")
		var fixture *authIntegrationFixture
		var user *authTestUser
		var grant res.AuthResDto
		newPassword := testutil.NewTestPassword()
		a.Step("Arrange", func(_ *allure.Context) {
			fixture = newAuthIntegrationFixture(t)
			user = fixture.newUser(t)
			testutil.ExpireAuthPassword(t, fixture.db, user.ID)
		})
		a.Step("Act", func(_ *allure.Context) {
			pending := fixture.beginLogin(t, user, user.Password, http.StatusOK)
			grant = fixture.verify(t, pending.ChallengeID, http.StatusOK)
			require.Equal(t, "password_change_required", grant.Next)
			require.True(t, grant.Token == "")
			fixture.profile(t, grant.ChallengeID, http.StatusUnauthorized)
			fixture.changePassword(t, grant.ChallengeID, newPassword)
		})
		a.Step("Assert", func(_ *allure.Context) {
			fixture.beginLogin(t, user, user.Password, http.StatusUnauthorized)
			pending := fixture.beginLogin(t, user, newPassword, http.StatusOK)
			session := fixture.verify(t, pending.ChallengeID, http.StatusOK)
			fixture.profile(t, session.Token, http.StatusOK)
			fixture.request(t, http.MethodPost, "/api/v2/password-change", "", map[string]string{"challenge_id": grant.ChallengeID, "password": testutil.NewTestPassword()}, http.StatusUnauthorized, nil)
		})
	}, authIntegrationLabels()...)
}

func TestIntegration_Auth_CodeLimitsAndExpiry(t *testing.T) {
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName("Исчерпанный или просроченный код отклоняется")
		var fixture *authIntegrationFixture
		var exhausted, expired res.AuthResDto
		a.Step("Arrange", func(_ *allure.Context) {
			fixture = newAuthIntegrationFixture(t)
			first := fixture.newUser(t)
			exhausted = fixture.beginLogin(t, first, first.Password, http.StatusOK)
			second := fixture.newUser(t)
			expired = fixture.beginLogin(t, second, second.Password, http.StatusOK)
		})
		a.Step("Act", func(_ *allure.Context) {
			for attempt := 0; attempt < 5; attempt++ {
				fixture.request(t, http.MethodPost, "/api/v2/sessions/verify", "", map[string]string{"challenge_id": exhausted.ChallengeID, "code": "bad"}, http.StatusUnauthorized, nil)
			}
			testutil.ExpireAuthCode(t, fixture.db, expired.ChallengeID)
		})
		a.Step("Assert", func(_ *allure.Context) {
			fixture.verify(t, exhausted.ChallengeID, http.StatusUnauthorized)
			fixture.verify(t, expired.ChallengeID, http.StatusUnauthorized)
		})
	}, authIntegrationLabels()...)
}

func TestIntegration_Auth_CodeConsumedOnceConcurrently(t *testing.T) {
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName("Одновременная проверка кода создаёт только один сеанс")
		var fixture *authIntegrationFixture
		var pending res.AuthResDto
		a.Step("Arrange", func(_ *allure.Context) {
			fixture = newAuthIntegrationFixture(t)
			user := fixture.newUser(t)
			pending = fixture.beginLogin(t, user, user.Password, http.StatusOK)
		})
		var results []error
		a.Step("Act", func(_ *allure.Context) { results = fixture.verifyConcurrently(t, pending.ChallengeID) })
		a.Step("Assert", func(_ *allure.Context) {
			successes := 0
			for _, err := range results {
				if err == nil {
					successes++
				} else {
					require.ErrorIs(t, err, authflow.ErrCode)
				}
			}
			require.Equal(t, 1, successes)
		})
	}, authIntegrationLabels()...)
}

func TestIntegration_Auth_MailFailureRollsBackChallenge(t *testing.T) {
	allure.Wrap(t, func(a *allure.Context) {
		a.DisplayName("Ошибка отправки не оставляет активный код и разрешает повтор")
		var fixture *authIntegrationFixture
		var user *authTestUser
		a.Step("Arrange", func(_ *allure.Context) {
			fixture = newAuthIntegrationFixture(t)
			user = fixture.newUser(t)
			fixture.sender.FailWith(errors.New("simulated SMTP outage"))
		})
		a.Step("Act", func(_ *allure.Context) { fixture.beginLogin(t, user, user.Password, http.StatusServiceUnavailable) })
		a.Step("Assert", func(_ *allure.Context) {
			require.Zero(t, fixture.challengeCount(t, user))
			fixture.sender.FailWith(nil)
			pending := fixture.beginLogin(t, user, user.Password, http.StatusOK)
			require.NotEmpty(t, pending.ChallengeID)
		})
	}, authIntegrationLabels()...)
}
