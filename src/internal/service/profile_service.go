package service

import (
	"context"
	stderrors "errors"

	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	"github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/service/command"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

type IProfileService interface {
	GetProfile(ctx context.Context, cmd *command.GetProfileCmd) (*res.ProfileResDto, error)
	UpdateProfile(ctx context.Context, cmd *command.UpdateProfileCmd) (*res.ProfileResDto, error)
}

type ProfileService struct {
	references *profileReferenceValidator
	lab5       bool
	userRepo   user.IUserRepository
}

func NewProfileService(i do.Injector) (IProfileService, error) {
	userRepo := do.MustInvoke[user.IUserRepository](i)

	cfg := do.MustInvoke[*config.Config](i)
	var references *profileReferenceValidator
	if cfg.ServiceRole == "users" {
		references = newProfileReferenceValidator()
	}
	return &ProfileService{userRepo: userRepo, lab5: cfg.AuthMode == "lab5", references: references}, nil
}

func (s *ProfileService) GetProfile(ctx context.Context, cmd *command.GetProfileCmd) (*res.ProfileResDto, error) {
	u, err := s.userRepo.FindByID(ctx, cmd.UserID)
	if stderrors.Is(err, errors.ErrUserNotFound) {
		return nil, errors.ErrUnauthorized.WithSource()
	}
	if err != nil {
		return nil, err
	}
	if u == nil {
		return nil, errors.ErrUnauthorized.WithSource()
	}
	return res.NewProfileResDto(u), nil
}

func (s *ProfileService) UpdateProfile(ctx context.Context, cmd *command.UpdateProfileCmd) (*res.ProfileResDto, error) {
	if err := s.references.validate(ctx, cmd.Illnesses, cmd.Allergies); err != nil {
		return nil, err
	}
	u, err := s.userRepo.FindByID(ctx, cmd.ID)
	if stderrors.Is(err, errors.ErrUserNotFound) {
		return nil, errors.ErrUnauthorized.WithSource()
	}
	if err != nil {
		return nil, err
	}
	if u == nil {
		return nil, errors.ErrUnauthorized.WithSource()
	}

	if s.lab5 && cmd.Email != nil && *cmd.Email != u.Email {
		return nil, errors.New("EMAIL_IMMUTABLE", "Смена почты в режиме ЛР5 недоступна.", 403)
	}
	updated, err := user.NewUpdatedUser(u, cmd.Email, cmd.Sex, cmd.Weight, cmd.Age,
		cmd.IsPregnant, cmd.IsDriver, cmd.Illnesses, cmd.Allergies)
	if err != nil {
		return nil, err
	}

	err = s.userRepo.Update(ctx, updated)
	if err != nil {
		return nil, err
	}

	return res.NewProfileResDto(updated), nil
}
