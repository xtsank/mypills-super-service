package handler

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/service"
	"github.com/xtsank/mypills-super-service/src/internal/service/command"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/req"
	_ "github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
	"github.com/xtsank/mypills-super-service/src/internal/transport/middleware"
)

type AuthHandler struct {
	auth service.IAuthService
	flow *authflow.Service
}

func NewAuthHandler(i do.Injector) (*AuthHandler, error) {
	auth := do.MustInvoke[service.IAuthService](i)
	return &AuthHandler{auth: auth, flow: auth.(*service.AuthService).Lab5Flow()}, nil
}

func (h *AuthHandler) RegisterRoutes(rg *gin.RouterGroup) {
	rg.POST("/users", h.Register)
	rg.POST("/sessions", h.Login)
	rg.GET("/auth/settings", func(c *gin.Context) {
		c.Set(middleware.ResponsePayloadKey, gin.H{"email_2fa": h.flow != nil})
		c.Set(middleware.ResponseStatusKey, http.StatusOK)
	})
	if h.flow != nil {
		rg.POST("/sessions/verify", h.Verify)
		rg.POST("/password-recovery", h.Recover)
		rg.POST("/password-change", h.ChangePassword)
	}
}

type CodeRequest struct {
	ChallengeID string `json:"challenge_id" required:"true"`
	Code        string `json:"code" required:"true"`
}
type RecoveryRequest struct {
	Login string `json:"login" required:"true"`
}
type PasswordChangeRequest struct {
	ChallengeID string `json:"challenge_id" required:"true"`
	Password    string `json:"password" required:"true"`
}

// Verify godoc
// @Summary Подтвердить email-код входа или восстановления (AUTH_MODE=lab5)
// @Tags Auth
// @Accept json
// @Produce json
// @Param input body CodeRequest true "Одноразовый код"
// @Success 200 {object} res.AuthResDto
// @Failure 401 {object} apperrors.AppError
// @Router /api/v2/sessions/verify [post]
func (h *AuthHandler) Verify(c *gin.Context) {
	var input CodeRequest
	if !bindBody(c, &input) {
		return
	}
	id, err := uuid.Parse(input.ChallengeID)
	if err != nil {
		_ = c.Error(apperrors.ErrInvalidInput)
		return
	}
	owner, err := h.flow.Store.Owner(c.Request.Context(), id)
	if err != nil {
		_ = c.Error(err)
		return
	}
	result, err := h.flow.Verify(c.Request.Context(), id, input.Code, owner)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Set(middleware.ResponsePayloadKey, result)
	c.Set(middleware.ResponseStatusKey, http.StatusOK)
}

// Recover godoc
// @Summary Запросить email-код восстановления (AUTH_MODE=lab5)
// @Tags Auth
// @Accept json
// @Produce json
// @Param input body RecoveryRequest true "Логин"
// @Success 200 {object} res.AuthResDto
// @Failure 429 {object} apperrors.AppError
// @Router /api/v2/password-recovery [post]
func (h *AuthHandler) Recover(c *gin.Context) {
	var input RecoveryRequest
	if !bindBody(c, &input) {
		return
	}
	result, err := h.flow.Recover(c.Request.Context(), input.Login)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Set(middleware.ResponsePayloadKey, result)
	c.Set(middleware.ResponseStatusKey, http.StatusOK)
}

// ChangePassword godoc
// @Summary Установить новый пароль по одноразовому разрешению (AUTH_MODE=lab5)
// @Tags Auth
// @Accept json
// @Produce json
// @Param input body PasswordChangeRequest true "Разрешение и новый пароль"
// @Success 204
// @Failure 401 {object} apperrors.AppError
// @Router /api/v2/password-change [post]
func (h *AuthHandler) ChangePassword(c *gin.Context) {
	var input PasswordChangeRequest
	if !bindBody(c, &input) {
		return
	}
	id, err := uuid.Parse(input.ChallengeID)
	if err != nil {
		_ = c.Error(apperrors.ErrInvalidInput)
		return
	}
	owner, err := h.flow.Store.Owner(c.Request.Context(), id)
	if err != nil {
		_ = c.Error(err)
		return
	}
	if err := h.flow.ChangePassword(c.Request.Context(), id, owner, input.Password); err != nil {
		_ = c.Error(err)
		return
	}
	c.Status(http.StatusNoContent)
}

func (h *AuthHandler) Register(c *gin.Context) {
	var input req.RegisterUserDto
	if !bindBody(c, &input) {
		return
	}
	cmd := command.NewCreateUserCmd(
		input.Login, input.Email, input.Password, input.Sex, input.Weight, input.Age,
		input.IsPregnant, input.IsDriver, input.Illnesses, input.Allergies)
	result, err := h.auth.Register(c.Request.Context(), cmd)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Header("Location", "/api/v2/users/me")
	c.Set(middleware.ResponsePayloadKey, result)
	c.Set(middleware.ResponseStatusKey, http.StatusCreated)
}

func (h *AuthHandler) Login(c *gin.Context) {
	var input req.SessionDto
	if !bindBody(c, &input) {
		return
	}
	cmd, err := command.NewLoginUserCmd(input.Login, input.Password)
	if err != nil {
		_ = c.Error(err)
		return
	}
	result, err := h.auth.Login(c.Request.Context(), cmd)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Set(middleware.ResponsePayloadKey, result)
	c.Set(middleware.ResponseStatusKey, http.StatusOK)
}
