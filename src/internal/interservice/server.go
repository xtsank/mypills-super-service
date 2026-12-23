package interservice

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"net/http"
	"strings"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/dictionary"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
)

// Profile is the minimum data needed by the recommendation service. It never
// contains password hashes or authentication state.
type Profile struct {
	ID         uuid.UUID   `json:"id"`
	Weight     int         `json:"weight"`
	Age        int         `json:"age"`
	IsPregnant bool        `json:"is_pregnant"`
	IsDriver   bool        `json:"is_driver"`
	Illnesses  []uuid.UUID `json:"illnesses"`
	Allergies  []uuid.UUID `json:"allergies"`
}

type ProfileReader interface {
	FindByID(context.Context, uuid.UUID) (*user.User, error)
}
type CatalogReader interface {
	FindByID(context.Context, uuid.UUID) (*medicine.Medicine, error)
	FindByIllness(context.Context, uuid.UUID) ([]*medicine.Medicine, error)
}
type DictionaryReader interface {
	ListUnits(context.Context) ([]dictionary.Item, error)
	ListIllnesses(context.Context) ([]dictionary.Item, error)
	ListSubstances(context.Context) ([]dictionary.Item, error)
}

type Server struct {
	Token    string
	Profiles ProfileReader
	Catalog  CatalogReader
	Units    DictionaryReader
}

// ServeHTTP serves internal read-only operations. Deployments must also keep
// this route inaccessible through the public gateway.
func (s Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	token := r.Header.Get("X-Internal-Token")
	if s.Token == "" || subtle.ConstantTimeCompare([]byte(token), []byte(s.Token)) != 1 {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	path := strings.TrimPrefix(r.URL.Path, "/internal/v1/")
	var value any
	var err error
	switch {
	case strings.HasPrefix(path, "profiles/") && s.Profiles != nil:
		id, e := uuid.Parse(strings.TrimPrefix(path, "profiles/"))
		if e != nil {
			http.Error(w, "invalid id", 400)
			return
		}
		u, e := s.Profiles.FindByID(r.Context(), id)
		if errors.Is(e, apperrors.ErrUserNotFound) {
			http.NotFound(w, r)
			return
		}
		if e != nil {
			http.Error(w, "profile unavailable", 503)
			return
		}
		if u == nil {
			http.NotFound(w, r)
			return
		}
		value = Profile{ID: u.ID, Weight: u.Weight, Age: u.Age, IsPregnant: u.IsPregnant, IsDriver: u.IsDriver, Illnesses: u.Illnesses, Allergies: u.Allergies}
	case path == "medicines/batch" && s.Catalog != nil:
		ids := r.URL.Query()["id"]
		if len(ids) == 0 || len(ids) > 100 {
			http.Error(w, "expected 1 to 100 ids", http.StatusBadRequest)
			return
		}
		results := make([]*medicine.Medicine, 0, len(ids))
		for _, raw := range ids {
			id, parseErr := uuid.Parse(raw)
			if parseErr != nil {
				http.Error(w, "invalid id", http.StatusBadRequest)
				return
			}
			item, lookupErr := s.Catalog.FindByID(r.Context(), id)
			if errors.Is(lookupErr, apperrors.ErrMedicineNotFound) || (lookupErr == nil && item == nil) {
				http.NotFound(w, r)
				return
			}
			if lookupErr != nil {
				http.Error(w, "catalog unavailable", http.StatusServiceUnavailable)
				return
			}
			results = append(results, item)
		}
		value = results
	case path == "medicines" && s.Catalog != nil:
		id, e := uuid.Parse(r.URL.Query().Get("illness_id"))
		if e != nil {
			http.Error(w, "invalid illness id", 400)
			return
		}
		value, err = s.Catalog.FindByIllness(r.Context(), id)
	case path == "units" && s.Units != nil:
		value, err = s.Units.ListUnits(r.Context())
	case path == "illnesses" && s.Units != nil:
		value, err = s.Units.ListIllnesses(r.Context())
	case path == "substances" && s.Units != nil:
		value, err = s.Units.ListSubstances(r.Context())
	default:
		http.NotFound(w, r)
		return
	}
	if err != nil {
		http.Error(w, "dependency unavailable", 503)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(value)
}
