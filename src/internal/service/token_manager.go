package service

import (
	"context"
	"errors"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
)

type TokenManager interface {
	GenerateToken(userID uuid.UUID, isAdmin bool) (string, error)
	VerifyToken(tokenStr string) (uuid.UUID, bool, error)
}

type JWTManager struct {
	lab5      bool
	store     authflow.Store
	secretKey string
	duration  time.Duration
}

func NewJWTManager(i do.Injector) (TokenManager, error) {
	cfg := do.MustInvoke[*config.Config](i)

	secret, duration := cfg.GetJWTConfig()

	var store authflow.Store
	if cfg.AuthMode == "lab5" {
		store = do.MustInvoke[authflow.Store](i)
	}
	return &JWTManager{
		lab5: cfg.AuthMode == "lab5", store: store,
		secretKey: secret,
		duration:  duration,
	}, nil
}

type UserClaims struct {
	AuthVersion int    `json:"auth_version,omitempty"`
	Purpose     string `json:"purpose,omitempty"`
	jwt.RegisteredClaims
	UserID  uuid.UUID `json:"user_id"`
	IsAdmin bool      `json:"is_admin"`
}

func (m *JWTManager) GenerateToken(userID uuid.UUID, isAdmin bool) (string, error) {
	if m.lab5 {
		return "", apperrors.ErrUnauthorized
	}
	return m.GenerateVersionedToken(userID, isAdmin, 0)
}

func (m *JWTManager) GenerateVersionedToken(userID uuid.UUID, isAdmin bool, version int) (string, error) {
	claims := UserClaims{
		AuthVersion: version,
		RegisteredClaims: jwt.RegisteredClaims{
			ExpiresAt: jwt.NewNumericDate(time.Now().Add(m.duration)),
			IssuedAt:  jwt.NewNumericDate(time.Now()),
		},
		UserID:  userID,
		IsAdmin: isAdmin,
	}

	if m.lab5 {
		claims.Purpose = "access"
	}
	token := jwt.NewWithClaims(jwt.SigningMethodHS256, claims)

	signedToken, err := token.SignedString([]byte(m.secretKey))
	if err != nil {
		return "", apperrors.ErrInternal.WithError(err)
	}

	return signedToken, nil
}

func (m *JWTManager) VerifyToken(tokenStr string) (uuid.UUID, bool, error) {
	token, err := jwt.ParseWithClaims(tokenStr, &UserClaims{}, func(token *jwt.Token) (interface{}, error) {
		if token.Method != jwt.SigningMethodHS256 {
			return nil, errors.New("unexpected signing method")
		}
		return []byte(m.secretKey), nil
	})

	if err != nil {
		return uuid.Nil, false, apperrors.ErrUnauthorized.WithError(err)
	}

	if claims, ok := token.Claims.(*UserClaims); ok && token.Valid {
		if err := m.validateSession(claims); err != nil {
			return uuid.Nil, false, err
		}
		return claims.UserID, claims.IsAdmin, nil
	}

	return uuid.Nil, false, apperrors.ErrUnauthorized.WithSource()
}

func (m *JWTManager) validateSession(claims *UserClaims) error {
	if m.lab5 {
		if claims.Purpose != "access" || claims.AuthVersion < 1 {
			return apperrors.ErrUnauthorized
		}
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		state, err := m.store.Session(ctx, claims.UserID)
		if err != nil {
			return apperrors.ErrUnauthorized
		}
		if state.Version != claims.AuthVersion || state.Locked || !time.Now().Before(state.Changed.Add(authflow.PasswordLifetime)) {
			return apperrors.ErrUnauthorized
		}
	}
	return nil
}
