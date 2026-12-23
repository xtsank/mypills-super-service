package main

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jmoiron/sqlx"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/samber/do/v2"
	"github.com/swaggo/files"
	swaggerFilesV2 "github.com/swaggo/files/v2"
	"github.com/swaggo/gin-swagger"
	legacySwaggerDocs "github.com/xtsank/mypills-super-service/docs/swagger"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	"github.com/xtsank/mypills-super-service/src/internal/domain/dictionary"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	pgDB "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
	pgRepo "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/repository"
	"github.com/xtsank/mypills-super-service/src/internal/interservice"
	"github.com/xtsank/mypills-super-service/src/internal/observability"
	"github.com/xtsank/mypills-super-service/src/internal/service"
	"github.com/xtsank/mypills-super-service/src/internal/transport/handler"
	"github.com/xtsank/mypills-super-service/src/internal/transport/middleware"
)

type App struct {
	i      do.Injector
	router *gin.Engine
}

func (app *App) provideMiddleware() {
	do.Provide(app.i, middleware.NewLogger)
	do.Provide(app.i, config.NewConfig)

	do.Provide(app.i, pgDB.NewPostgresDB)
	do.Provide(app.i, pgDB.NewObservedDB)
}

func (app *App) provideRepo() {
	do.Provide(app.i, pgRepo.NewPostgresUserRepository)
	do.Provide(app.i, pgRepo.NewAuthFlowStore)
	do.Provide(app.i, pgRepo.NewPostgresMedicineRepository)
	do.Provide(app.i, pgRepo.NewPostgresMedicineCatalogRepository)
	do.Provide(app.i, pgRepo.NewPostgresLegacyCabinetItemRepository)
	do.Provide(app.i, pgRepo.NewPostgresCabinetRepository)
	do.Provide(app.i, pgRepo.NewPostgresCabinetItemRepository)
	do.Provide(app.i, pgRepo.NewPostgresRestockRepository)
	do.Provide(app.i, pgRepo.NewPostgresDictionaryRepository)
}

func (app *App) provideService() {
	do.Provide(app.i, service.NewAuthService)
	do.Provide(app.i, service.NewAdminService)
	do.Provide(app.i, service.NewLegacyCabinetService)
	do.Provide(app.i, service.NewCabinetService)
	do.Provide(app.i, service.NewCabinetItemsService)
	do.Provide(app.i, service.NewRestockService)
	do.Provide(app.i, service.NewLegacyMedicineService)
	do.Provide(app.i, service.NewMedicineCatalogService)
	do.Provide(app.i, service.NewRecommendationService)
	do.Provide(app.i, service.NewProfileService)
	do.Provide(app.i, service.NewDictionaryService)
	do.Provide(app.i, service.NewBcryptHasher)
	do.Provide(app.i, service.NewJWTManager)
}

func (app *App) provideHandler() {
	do.Provide(app.i, handler.NewLegacyAuthHandler)
	do.Provide(app.i, handler.NewLegacyCabinetHandler)
	do.Provide(app.i, handler.NewCabinetHandler)
	do.Provide(app.i, handler.NewCabinetItemsHandler)
	do.Provide(app.i, handler.NewAuthHandler)
	do.Provide(app.i, handler.NewProfileHandler)
	do.Provide(app.i, handler.NewReferenceHandler)
	do.Provide(app.i, handler.NewRestockHandler)
	do.Provide(app.i, handler.NewMedicineCatalogHandler)
	do.Provide(app.i, handler.NewRecommendationHandler)
	do.Provide(app.i, handler.NewLegacyProfileHandler)
	do.Provide(app.i, handler.NewLegacyMedicineHandler)
	do.Provide(app.i, handler.NewLegacyAdminHandler)
	do.Provide(app.i, handler.NewLegacyDictionaryHandler)
}

func (app *App) provideAll() {
	app.provideMiddleware()
	app.provideRepo()
	app.provideService()
	app.provideHandler()
}

func (app *App) initSwagger() {
	cfg := do.MustInvoke[*config.Config](app.i)
	prefix := cfg.URLPrefix
	specPath := prefix + "/api/spec/v2.yaml"
	if cfg.ServiceRole != "" {
		specPath = prefix + "/api/spec/combined.yaml"
	}
	app.router.GET("/api/spec/v2.yaml", func(c *gin.Context) {
		const contractPath = "docs/openapi/v2.yaml"
		if prefix == "" {
			c.File(contractPath)
			return
		}
		contract, err := os.ReadFile(contractPath)
		if err != nil {
			c.AbortWithStatus(http.StatusInternalServerError)
			return
		}
		// The source contract lists paths from /api/v2 and has no servers entry.
		mirroredContract := append([]byte("servers:\n  - url: "+prefix+"\n"), contract...)
		c.Data(http.StatusOK, "application/yaml", mirroredContract)
	})
	app.router.GET("/swagger", func(c *gin.Context) {
		c.Redirect(http.StatusFound, prefix+"/swagger/")
	})
	swagger := app.router.Group("/swagger")
	v2Files := http.StripPrefix("/swagger/", http.FileServer(http.FS(swaggerFilesV2.FS)))
	swagger.GET("/*any", func(c *gin.Context) {
		if c.Param("any") == "/swagger-initializer.js" {
			c.Data(http.StatusOK, "application/javascript", []byte(fmt.Sprintf(`window.onload = function () {
  const ui = SwaggerUIBundle({
    url: %q,
    dom_id: "#swagger-ui",
    deepLinking: true,
    presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
    layout: "StandaloneLayout",
    responseInterceptor: function (response) {
      if (response.status === 200 && response.url &&
          [%q, %q].includes(new URL(response.url, window.location.origin).pathname)) {
        try {
          const body = response.body || JSON.parse(response.text || "{}");
          if (typeof body.token === "string") {
            ui.preauthorizeApiKey("bearerAuth", body.token);
          }
        } catch (error) {
          console.warn("Could not authorize Swagger UI with the issued token", error);
        }
      }
      return response;
    }
  });
};`, specPath, prefix+"/api/v2/sessions", prefix+"/api/v2/sessions/verify")))
			return
		}
		v2Files.ServeHTTP(c.Writer, c.Request)
	})
	app.router.GET("/swagger-v1", func(c *gin.Context) {
		c.Redirect(http.StatusFound, prefix+"/swagger-v1/index.html")
	})
	legacySwaggerDocs.SwaggerInfo.BasePath = prefix + "/api/v1"
	legacySwagger := app.router.Group("/swagger-v1")
	v1Files := *swaggerFiles.Handler
	v1Swagger := ginSwagger.WrapHandler(&v1Files)
	legacySwagger.GET("/*any", func(c *gin.Context) {
		if c.Param("any") == "/" {
			c.Redirect(http.StatusFound, prefix+"/swagger-v1/index.html")
			return
		}
		v1Swagger(c)
	})
}

func (app *App) initReadiness() {
	db := do.MustInvoke[*sqlx.DB](app.i)
	app.router.GET("/ready", func(c *gin.Context) {
		ctx, cancel := context.WithTimeout(c.Request.Context(), time.Second)
		defer cancel()

		if err := db.PingContext(ctx); err != nil {
			c.String(http.StatusServiceUnavailable, "not ready\n")
			return
		}
		c.String(http.StatusOK, "ready\n")
	})
}

func (app *App) initMiddlewares() {
	app.router.Use(observability.Middleware())
	app.router.Use(middleware.Cors())
	app.router.Use(middleware.Logger(app.i))
	app.router.Use(middleware.ResponseHandler())
	app.router.Use(middleware.ErrorHandler())
	if do.MustInvoke[*config.Config](app.i).ReadOnly {
		app.router.Use(middleware.ReadOnly())
	}
}

func (app *App) initRoutes() {
	role := do.MustInvoke[*config.Config](app.i).ServiceRole
	if role != "" {
		app.initServiceRoutes(role)
		return
	}
	authHandler := do.MustInvoke[*handler.LegacyAuthHandler](app.i)
	dictionaryHandler := do.MustInvoke[*handler.LegacyDictionaryHandler](app.i)
	cabinetHandler := do.MustInvoke[*handler.LegacyCabinetHandler](app.i)
	profileHandler := do.MustInvoke[*handler.LegacyProfileHandler](app.i)
	medicineHandler := do.MustInvoke[*handler.LegacyMedicineHandler](app.i)
	adminHandler := do.MustInvoke[*handler.LegacyAdminHandler](app.i)
	for _, prefix := range []string{"", "/api/v1"} {
		legacy := app.router.Group(prefix)
		authHandler.RegisterRoutes(legacy)
		dictionaryHandler.RegisterRoutes(legacy)

		protected := legacy.Group("")
		protected.Use(middleware.TokenVerifier(app.i))
		cabinetHandler.RegisterRoutes(protected)
		profileHandler.RegisterRoutes(protected)
		medicineHandler.RegisterRoutes(protected)

		admin := protected.Group("")
		admin.Use(middleware.AdminOnly())
		adminHandler.RegisterRoutes(admin)
	}

	v2Public := app.router.Group("/api/v2")
	do.MustInvoke[*handler.AuthHandler](app.i).RegisterRoutes(v2Public)
	do.MustInvoke[*handler.ReferenceHandler](app.i).RegisterRoutes(v2Public)

	v2Protected := app.router.Group("/api/v2")
	v2Protected.Use(middleware.TokenVerifier(app.i))
	do.MustInvoke[*handler.ProfileHandler](app.i).RegisterRoutes(v2Protected)
	do.MustInvoke[*handler.CabinetHandler](app.i).RegisterRoutes(v2Protected)
	do.MustInvoke[*handler.CabinetItemsHandler](app.i).RegisterRoutes(v2Protected)
	do.MustInvoke[*handler.RestockHandler](app.i).RegisterRoutes(v2Protected)
	do.MustInvoke[*handler.MedicineCatalogHandler](app.i).RegisterRoutes(v2Protected)
	do.MustInvoke[*handler.RecommendationHandler](app.i).RegisterRoutes(v2Protected)
	v2Admin := v2Protected.Group("")
	v2Admin.Use(middleware.AdminOnly())
	do.MustInvoke[*handler.MedicineCatalogHandler](app.i).RegisterAdminRoutes(v2Admin)
}

// initServiceRoutes exposes only the externally owned API v2 routes.
func (app *App) initServiceRoutes(role string) {
	if token := os.Getenv("INTERNAL_SERVICE_TOKEN"); token != "" {
		internal := interservice.Server{Token: token}
		switch role {
		case "users":
			internal.Profiles = do.MustInvoke[user.IUserRepository](app.i)
		case "catalog":
			internal.Catalog = do.MustInvoke[medicine.IMedicineRepository](app.i)
			internal.Units = do.MustInvoke[dictionary.IRepository](app.i)
		}
		if role != "cabinets" {
			app.router.Any("/internal/v1/*path", gin.WrapH(internal))
		}
	}
	public := app.router.Group("/api/v2")
	protected := app.router.Group("/api/v2")
	protected.Use(middleware.TokenVerifier(app.i))
	switch role {
	case "users":
		do.MustInvoke[*handler.AuthHandler](app.i).RegisterRoutes(public)
		do.MustInvoke[*handler.ProfileHandler](app.i).RegisterRoutes(protected)
	case "catalog":
		do.MustInvoke[*handler.ReferenceHandler](app.i).RegisterRoutes(public)
		catalog := do.MustInvoke[*handler.MedicineCatalogHandler](app.i)
		catalog.RegisterRoutes(protected)
		admin := protected.Group("")
		admin.Use(middleware.AdminOnly())
		catalog.RegisterAdminRoutes(admin)
	case "cabinets":
		do.MustInvoke[*handler.CabinetHandler](app.i).RegisterRoutes(protected)
		do.MustInvoke[*handler.CabinetItemsHandler](app.i).RegisterRoutes(protected)
		do.MustInvoke[*handler.RestockHandler](app.i).RegisterRoutes(protected)
		do.MustInvoke[*handler.RecommendationHandler](app.i).RegisterRoutes(protected)
	}
}

func (app *App) initAll() {
	app.initSwagger()
	app.initReadiness()

	db := do.MustInvoke[*sqlx.DB](app.i)
	registry := prometheus.NewRegistry()
	registry.MustRegister(collectors.NewDBStatsCollector(db.DB, "application"))
	registry.MustRegister(do.MustInvoke[*pgDB.ObservedDB](app.i))
	app.router.GET("/metrics", gin.WrapH(promhttp.HandlerFor(registry, promhttp.HandlerOpts{})))
	app.router.Use(middleware.HTTPMetrics(registry))

	app.initMiddlewares()
	app.initRoutes()
}

func NewApp() *App {
	gin.SetMode(gin.ReleaseMode)

	i := do.New()
	router := gin.New()

	app := &App{i, router}
	if _, err := observability.Init(context.Background(), os.Getenv("SERVICE_ROLE")); err != nil {
		panic(err)
	}

	app.provideAll()
	app.initAll()

	return app
}

func (app *App) Run() error {
	cfg := do.MustInvoke[*config.Config](app.i)
	logger := do.MustInvoke[*slog.Logger](app.i)
	addr := cfg.ServerAddress
	if addr != "" && addr[0] != ':' {
		addr = ":" + addr
	}

	logger.Info("server_start", slog.String("address", addr))

	return app.router.Run(addr)
}

func (app *App) Logger() *slog.Logger {
	return do.MustInvoke[*slog.Logger](app.i)
}
