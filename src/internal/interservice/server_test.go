package interservice

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
)

type profileFixture struct{ u *user.User }

func (f profileFixture) FindByID(context.Context, uuid.UUID) (*user.User, error) { return f.u, nil }

func TestProfileRequiresTokenAndOmitsCredentials(t *testing.T) {
	id := uuid.New()
	s := Server{Token: "internal-test-token", Profiles: profileFixture{&user.User{ID: id, Password: "secret-hash", Email: "private@example.test", Age: 32, Weight: 70}}}
	for _, tc := range []struct {
		token string
		want  int
	}{{"", http.StatusUnauthorized}, {"wrong", http.StatusUnauthorized}, {"internal-test-token", http.StatusOK}} {
		req := httptest.NewRequest(http.MethodGet, "/internal/v1/profiles/"+id.String(), nil)
		req.Header.Set("X-Internal-Token", tc.token)
		out := httptest.NewRecorder()
		s.ServeHTTP(out, req)
		if out.Code != tc.want {
			t.Fatalf("status %d, want %d", out.Code, tc.want)
		}
		if strings.Contains(out.Body.String(), "secret-hash") || strings.Contains(out.Body.String(), "private@example.test") {
			t.Fatal("profile exposed private credentials")
		}
	}
}

func TestReadClientProfileRoundTripAndFailure(t *testing.T) {
	id := uuid.New()
	s := Server{Token: "shared", Profiles: profileFixture{&user.User{ID: id, Age: 32, Weight: 70}}}
	httpClient := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		rec := httptest.NewRecorder()
		s.ServeHTTP(rec, r)
		return rec.Result(), nil
	})}
	c := ReadClient{BaseURL: "http://users", Token: "shared", HTTP: Client{HTTP: httpClient}}
	profile, err := c.Profile(context.Background(), id)
	if err != nil {
		t.Fatal(err)
	}
	if profile.ID != id || profile.Weight != 70 {
		t.Fatalf("unexpected profile: %+v", profile)
	}
	c.Token = "incorrect"
	if _, err := c.Profile(context.Background(), id); err == nil {
		t.Fatal("expected authorization failure")
	}
}

type catalogFixture struct {
	items map[uuid.UUID]*medicine.Medicine
}

func (f catalogFixture) FindByID(_ context.Context, id uuid.UUID) (*medicine.Medicine, error) {
	return f.items[id], nil
}
func (f catalogFixture) FindByIllness(context.Context, uuid.UUID) ([]*medicine.Medicine, error) {
	var out []*medicine.Medicine
	for _, m := range f.items {
		out = append(out, m)
	}
	return out, nil
}

func TestBatchContractAndMissingMedicine(t *testing.T) {
	id := uuid.New()
	s := Server{Token: "shared", Catalog: catalogFixture{items: map[uuid.UUID]*medicine.Medicine{id: {ID: id, Name: "sample", ExpireTime: 12}}}}
	httpClient := &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
		rec := httptest.NewRecorder()
		s.ServeHTTP(rec, r)
		return rec.Result(), nil
	})}
	c := ReadClient{BaseURL: "http://catalog", Token: "shared", HTTP: Client{HTTP: httpClient}}
	items, err := c.Medicines(context.Background(), []uuid.UUID{id})
	if err != nil || len(items) != 1 || items[0].ID != id || items[0].ExpireTime != 12 {
		t.Fatalf("items=%v err=%v", items, err)
	}
	_, err = c.Medicines(context.Background(), []uuid.UUID{uuid.New()})
	var httpErr *HTTPError
	if !errors.As(err, &httpErr) || httpErr.StatusCode != http.StatusNotFound {
		t.Fatalf("missing medicine: %v", err)
	}
}

type missingProfileFixture struct{}

func (missingProfileFixture) FindByID(context.Context, uuid.UUID) (*user.User, error) {
	return nil, apperrors.ErrUserNotFound
}
func TestMissingProfileReturnsNotFound(t *testing.T) {
	s := Server{Token: "shared", Profiles: missingProfileFixture{}}
	req := httptest.NewRequest(http.MethodGet, "/internal/v1/profiles/"+uuid.New().String(), nil)
	req.Header.Set("X-Internal-Token", "shared")
	rec := httptest.NewRecorder()
	s.ServeHTTP(rec, req)
	if rec.Code != http.StatusNotFound {
		t.Fatalf("got %d, want 404", rec.Code)
	}
}
