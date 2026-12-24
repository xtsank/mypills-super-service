package main

import (
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/service"
	"github.com/xtsank/mypills-super-service/src/internal/transport/handler"
)

type routeTestTokenManager struct{}

func (routeTestTokenManager) GenerateToken(uuid.UUID, bool) (string, error) { return "", nil }
func (routeTestTokenManager) VerifyToken(string) (uuid.UUID, bool, error) {
	return uuid.Nil, false, nil
}

func TestServiceRolesExposeOnlyOwnedRoutes(t *testing.T) {
	gin.SetMode(gin.TestMode)
	for _, tc := range []struct{ role, expected, excluded string }{
		{"users", "POST /api/v2/users", "GET /api/v2/medicines"},
		{"catalog", "GET /api/v2/medicines", "GET /api/v2/cabinets"},
		{"cabinets", "GET /api/v2/cabinets", "POST /api/v2/users"},
	} {
		t.Run(tc.role, func(t *testing.T) {
			i := do.New()
			do.ProvideValue[service.TokenManager](i, routeTestTokenManager{})
			do.ProvideValue(i, &handler.AuthHandler{})
			do.ProvideValue(i, &handler.ProfileHandler{})
			do.ProvideValue(i, &handler.ReferenceHandler{})
			do.ProvideValue(i, &handler.MedicineCatalogHandler{})
			do.ProvideValue(i, &handler.CabinetHandler{})
			do.ProvideValue(i, &handler.CabinetItemsHandler{})
			do.ProvideValue(i, &handler.RestockHandler{})
			do.ProvideValue(i, &handler.RecommendationHandler{})
			app := &App{i: i, router: gin.New()}
			app.initServiceRoutes(tc.role)
			routes := map[string]bool{}
			for _, route := range app.router.Routes() {
				routes[route.Method+" "+route.Path] = true
			}
			if !routes[tc.expected] {
				t.Errorf("missing route %s", tc.expected)
			}
			if routes[tc.excluded] {
				t.Errorf("unexpected route %s", tc.excluded)
			}
		})
	}
}
