package service

import (
	"context"
	stderrors "errors"
	"go.opentelemetry.io/otel"
	"time"

	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	"github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/service/command"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

type IAuthService interface {
	Register(ctx context.Context, cmd *command.CreateUserCmd) (*res.AuthResDto, error)
	Login(ctx context.Context, cmd *command.LoginUserCmd) (*res.AuthResDto, error)
}

type AuthService struct {
	references   *profileReferenceValidator
	flow         *authflow.Service
	userRepo     user.IUserRepository
	hasher       IPasswordHasher
	tokenManager TokenManager
}

func NewAuthService(i do.Injector) (IAuthService, error) {
	userRepo := do.MustInvoke[user.IUserRepository](i)
	hasher := do.MustInvoke[IPasswordHasher](i)
	tokenManager := do.MustInvoke[TokenManager](i)

	cfg := do.MustInvoke[*config.Config](i)
	var flow *authflow.Service
	if cfg.AuthMode == "lab5" {
		flow = &authflow.Service{Store: do.MustInvoke[authflow.Store](i), Hasher: hasher, Sender: cfg.Mail, Secret: []byte(cfg.JWTSecret), Now: time.Now, Users: userRepo, Token: tokenManager.(*JWTManager).GenerateVersionedToken}
	}
	var references *profileReferenceValidator
	if cfg.ServiceRole == "users" {
		references = newProfileReferenceValidator()
	}
	return &AuthService{
		references:   references,
		flow:         flow,
		userRepo:     userRepo,
		hasher:       hasher,
		tokenManager: tokenManager,
	}, nil
}

func (s *AuthService) Register(ctx context.Context, cmd *command.CreateUserCmd) (*res.AuthResDto, error) {
	ctx, span := otel.Tracer("mypills/service").Start(ctx, "service.AuthService.Register")
	defer span.End()
	if err := s.references.validate(ctx, cmd.Illnesses, cmd.Allergies); err != nil {
		return nil, err
	}
	if err := user.ValidatePassword(cmd.Password); err != nil {
		return nil, err
	}
	hashedPassword, err := s.hasher.Hash(cmd.Password)
	if err != nil {
		return nil, err
	}

	u, err := user.NewRegisteredUser(
		uuid.New(),
		cmd.Login,
		cmd.Email,
		hashedPassword,
		cmd.IsAdmin,
		cmd.Sex,
		cmd.Weight,
		cmd.Age,
		cmd.IsPregnant,
		cmd.IsDriver,
		cmd.Illnesses,
		cmd.Allergies,
	)
	if err != nil {
		return nil, err
	}
	exists, err := s.userRepo.ExistsByLogin(ctx, cmd.Login)
	if err != nil {
		return nil, err
	}
	if exists {
		return nil, errors.ErrUserExists.WithSource()
	}

	err = s.userRepo.Create(ctx, u)
	if err != nil {
		return nil, err
	}

	if s.flow != nil {
		return &res.AuthResDto{User: res.NewProfileResDto(u), Next: "login_required"}, nil
	}
	token, err := s.tokenManager.GenerateToken(u.ID, u.IsAdmin)
	if err != nil {
		return nil, err
	}

	return res.NewAuthResDto(u, token), nil
}

func (s *AuthService) Login(ctx context.Context, cmd *command.LoginUserCmd) (*res.AuthResDto, error) {
	ctx, span := otel.Tracer("mypills/service").Start(ctx, "service.AuthService.Login")
	defer span.End()
	if s.flow != nil {
		return s.flow.Login(ctx, cmd.Login, cmd.Password)
	}
	if err := user.ValidateLoginCredentials(cmd.Login, cmd.Password); err != nil {
		return nil, err
	}
	u, err := s.userRepo.FindByLogin(ctx, cmd.Login)
	if stderrors.Is(err, errors.ErrUserNotFound) {
		return nil, errors.ErrInvalidCredentials.WithSource()
	}
	if err != nil {
		return nil, err
	}

	if u == nil {
		return nil, errors.ErrInvalidCredentials.WithSource()
	}

	err = s.hasher.Compare(u.Password, cmd.Password)
	if err != nil {
		return nil, errors.ErrInvalidCredentials.WithSource()
	}

	token, err := s.tokenManager.GenerateToken(u.ID, u.IsAdmin)
	if err != nil {
		return nil, err
	}

	return res.NewAuthResDto(u, token), nil
}

// Lab5Flow is available only in the explicitly configured Lab 5 mode.
func (s *AuthService) Lab5Flow() *authflow.Service { return s.flow }
