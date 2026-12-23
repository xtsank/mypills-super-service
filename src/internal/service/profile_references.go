package service

import (
	"context"
	"net/http"
	"os"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/dictionary"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/interservice"
)

type profileReferenceValidator struct{ client interservice.ReadClient }

func newProfileReferenceValidator() *profileReferenceValidator {
	return &profileReferenceValidator{client: interservice.ReadClient{BaseURL: os.Getenv("CATALOG_SERVICE_URL"), Token: os.Getenv("INTERNAL_SERVICE_TOKEN")}}
}
func (v *profileReferenceValidator) validate(ctx context.Context, illnesses, allergies []uuid.UUID) error {
	if v == nil {
		return nil
	}
	check := func(ids []uuid.UUID, fetch func(context.Context) ([]dictionary.Item, error)) error {
		if len(ids) == 0 {
			return nil
		}
		entries, err := fetch(ctx)
		if err != nil {
			return apperrors.New("DEPENDENCY_UNAVAILABLE", "Каталог лекарств недоступен", http.StatusServiceUnavailable).WithError(err)
		}
		found := make(map[uuid.UUID]bool, len(entries))
		for _, entry := range entries {
			found[entry.ID] = true
		}
		for _, id := range ids {
			if !found[id] {
				return apperrors.ErrInvalidInput.WithSource()
			}
		}
		return nil
	}
	if err := check(illnesses, v.client.Illnesses); err != nil {
		return err
	}
	return check(allergies, v.client.Substances)
}
