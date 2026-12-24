package service

import (
	"context"
	"errors"
	"net/http"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/dictionary"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/interservice"
)

type remoteRecommendationUsers struct{ client interservice.ReadClient }

func (r remoteRecommendationUsers) FindByID(ctx context.Context, id uuid.UUID) (*user.User, error) {
	p, err := r.client.Profile(ctx, id)
	if err != nil {
		return nil, apperrors.New("DEPENDENCY_UNAVAILABLE", "Сервис пользователей недоступен", http.StatusServiceUnavailable).WithError(err)
	}
	return &user.User{ID: p.ID, Weight: p.Weight, Age: p.Age, IsPregnant: p.IsPregnant, IsDriver: p.IsDriver, Illnesses: p.Illnesses, Allergies: p.Allergies}, nil
}

type remoteRecommendationCatalog struct{ client interservice.ReadClient }

func (r remoteRecommendationCatalog) FindByID(ctx context.Context, id uuid.UUID) (*medicine.Medicine, error) {
	items, err := r.client.Medicines(ctx, []uuid.UUID{id})
	var httpErr *interservice.HTTPError
	if errors.As(err, &httpErr) && httpErr.StatusCode == http.StatusNotFound {
		return nil, apperrors.ErrMedicineNotFound.WithSource()
	}
	if err != nil {
		return nil, apperrors.New("DEPENDENCY_UNAVAILABLE", "Каталог лекарств недоступен", http.StatusServiceUnavailable).WithError(err)
	}
	if len(items) != 1 || items[0] == nil || items[0].ID != id {
		return nil, apperrors.New("DEPENDENCY_UNAVAILABLE", "Некорректный ответ каталога", http.StatusServiceUnavailable)
	}
	return items[0], nil
}

func (r remoteRecommendationCatalog) FindByIllness(ctx context.Context, id uuid.UUID) ([]*medicine.Medicine, error) {
	items, err := r.client.MedicinesByIllness(ctx, id)
	if err != nil {
		return nil, apperrors.New("DEPENDENCY_UNAVAILABLE", "Каталог лекарств недоступен", http.StatusServiceUnavailable).WithError(err)
	}
	return items, nil
}
func (r remoteRecommendationCatalog) ListUnits(ctx context.Context) ([]dictionary.Item, error) {
	items, err := r.client.Units(ctx)
	if err != nil {
		return nil, apperrors.New("DEPENDENCY_UNAVAILABLE", "Каталог лекарств недоступен", http.StatusServiceUnavailable).WithError(err)
	}
	return items, nil
}
