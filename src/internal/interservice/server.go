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
	value, err, ok := s.route(w, r)
	if !ok {
		return
	}
	if err != nil {
		http.Error(w, "dependency unavailable", 503)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(value)
}

func (s Server) profile(w http.ResponseWriter, r *http.Request, path string) (any, bool) {
	id, e := uuid.Parse(strings.TrimPrefix(path, "profiles/"))
	if e != nil {
		http.Error(w, "invalid id", 400)
		return nil, false
	}
	u, e := s.Profiles.FindByID(r.Context(), id)
	if errors.Is(e, apperrors.ErrUserNotFound) {
		http.NotFound(w, r)
		return nil, false
	}
	if e != nil {
		http.Error(w, "profile unavailable", 503)
		return nil, false
	}
	if u == nil {
		http.NotFound(w, r)
		return nil, false
	}
	return Profile{ID: u.ID, Weight: u.Weight, Age: u.Age, IsPregnant: u.IsPregnant, IsDriver: u.IsDriver, Illnesses: u.Illnesses, Allergies: u.Allergies}, true
}

func (s Server) medicineBatch(w http.ResponseWriter, r *http.Request) (any, bool) {
	ids := r.URL.Query()["id"]
	if len(ids) == 0 || len(ids) > 100 {
		http.Error(w, "expected 1 to 100 ids", http.StatusBadRequest)
		return nil, false
	}
	results := make([]*medicine.Medicine, 0, len(ids))
	for _, raw := range ids {
		id, parseErr := uuid.Parse(raw)
		if parseErr != nil {
			http.Error(w, "invalid id", http.StatusBadRequest)
			return nil, false
		}
		item, lookupErr := s.Catalog.FindByID(r.Context(), id)
		if errors.Is(lookupErr, apperrors.ErrMedicineNotFound) || (lookupErr == nil && item == nil) {
			http.NotFound(w, r)
			return nil, false
		}
		if lookupErr != nil {
			http.Error(w, "catalog unavailable", http.StatusServiceUnavailable)
			return nil, false
		}
		results = append(results, item)
	}
	return results, true
}

func (s Server) route(w http.ResponseWriter, r *http.Request) (any, error, bool) {
	path := strings.TrimPrefix(r.URL.Path, "/internal/v1/")
	var value any
	var err error
	switch {
	case s.hasProfiles(path):
		var ok bool
		value, ok = s.profile(w, r, path)
		if !ok {
			return nil, nil, false
		}
	case s.hasCatalog(path, "medicines/batch"):
		var ok bool
		value, ok = s.medicineBatch(w, r)
		if !ok {
			return nil, nil, false
		}
	case s.hasCatalog(path, "medicines"):
		id, e := uuid.Parse(r.URL.Query().Get("illness_id"))
		if e != nil {
			http.Error(w, "invalid illness id", 400)
			return nil, nil, false
		}
		value, err = s.Catalog.FindByIllness(r.Context(), id)
	case s.hasDictionary(path, "units"):
		value, err = s.Units.ListUnits(r.Context())
	case s.hasDictionary(path, "illnesses"):
		value, err = s.Units.ListIllnesses(r.Context())
	case s.hasDictionary(path, "substances"):
		value, err = s.Units.ListSubstances(r.Context())
	default:
		http.NotFound(w, r)
		return nil, nil, false
	}
	return value, err, true
}

func (s Server) hasProfiles(path string) bool {
	return strings.HasPrefix(path, "profiles/") && s.Profiles != nil
}
func (s Server) hasCatalog(path, want string) bool    { return path == want && s.Catalog != nil }
func (s Server) hasDictionary(path, want string) bool { return path == want && s.Units != nil }
