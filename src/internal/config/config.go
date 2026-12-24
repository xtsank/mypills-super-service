package config

import (
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"log/slog"

	"github.com/joho/godotenv"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
)

type Config struct {
	ServiceRole string
	AuthMode    string
	Mail        authflow.SMTP
	DBUser      string
	DBPassword  string
	DBName      string
	DBPort      string
	DBHost      string

	JWTSecret     string
	TokenDuration time.Duration

	DBMaxOpenConns    int
	DBMaxIdleConns    int
	DBConnMaxLifetime time.Duration
	DBConnMaxIdleTime time.Duration

	ServerAddress string
	ReadOnly      bool
	URLPrefix     string

	LogFile  string
	LogLevel slog.Level
	logger   *slog.Logger
}

func NewConfig(i do.Injector) (*Config, error) {
	logger := do.MustInvoke[*slog.Logger](i)

	if err := godotenv.Load(); err != nil {
		logger.Warn("No .env file found, reading from system environment")
	}

	durationInt := parseIntEnv(logger, "TOKEN_DURATION", 86400)

	maxOpen := parseIntEnv(logger, "DB_MAX_OPEN_CONNS", 25)
	maxIdle := parseIntEnv(logger, "DB_MAX_IDLE_CONNS", 10)
	maxLifetime := parseDurationEnv(logger, "DB_CONN_MAX_LIFETIME", time.Hour)
	maxIdleTime := parseDurationEnv(logger, "DB_CONN_MAX_IDLE_TIME", 5*time.Minute)

	logLevel := parseLogLevelEnv(logger, "LOG_LEVEL", slog.LevelDebug)
	logFile := os.Getenv("LOG_FILE")
	if logFile == "" {
		logFile = "logs/app.log"
	}

	authMode, mail, mode, role, prefix, err := configModes()
	if err != nil {
		return nil, err
	}

	return &Config{
		ServiceRole: role,
		AuthMode:    authMode, Mail: mail,
		DBUser:        os.Getenv("DB_USER"),
		DBPassword:    os.Getenv("DB_PASSWORD"),
		DBName:        os.Getenv("DB_NAME"),
		DBPort:        firstNonEmpty(os.Getenv("DB_PORT"), os.Getenv("POSTGRES_PORT")),
		DBHost:        firstNonEmpty(os.Getenv("DB_HOST"), os.Getenv("POSTGRES_HOST")),
		JWTSecret:     os.Getenv("SECRET_KEY"),
		TokenDuration: time.Duration(durationInt) * time.Second,

		DBMaxOpenConns:    maxOpen,
		DBMaxIdleConns:    maxIdle,
		DBConnMaxLifetime: maxLifetime,
		DBConnMaxIdleTime: maxIdleTime,

		ServerAddress: os.Getenv("SERVER_PORT"),
		ReadOnly:      mode == "read_only",
		URLPrefix:     prefix,

		LogFile:  logFile,
		LogLevel: logLevel,
		logger:   logger,
	}, nil
}

func (c *Config) GetJWTConfig() (string, time.Duration) {
	if c.JWTSecret == "" {
		c.logger.Error("JWT_SECRET is not set in environment")
		os.Exit(1)
	}

	return c.JWTSecret, c.TokenDuration
}

func parseIntEnv(logger *slog.Logger, key string, fallback int) int {
	val := os.Getenv(key)
	if val == "" {
		return fallback
	}
	parsed, err := strconv.Atoi(val)
	if err != nil {
		logger.Warn("Invalid env, using default", slog.String("key", key), slog.Any("error", err), slog.Int("default", fallback))
		return fallback
	}
	return parsed
}

func parseDurationEnv(logger *slog.Logger, key string, fallback time.Duration) time.Duration {
	val := os.Getenv(key)
	if val == "" {
		return fallback
	}
	parsed, err := time.ParseDuration(val)
	if err != nil {
		logger.Warn("Invalid env, using default", slog.String("key", key), slog.Any("error", err), slog.String("default", fallback.String()))
		return fallback
	}
	return parsed
}

func firstNonEmpty(values ...string) string {
	for _, value := range values {
		if value != "" {
			return value
		}
	}
	return ""
}

func parseLogLevelEnv(logger *slog.Logger, key string, fallback slog.Level) slog.Level {
	val := strings.ToLower(strings.TrimSpace(os.Getenv(key)))
	if val == "" {
		return fallback
	}

	switch val {
	case "debug":
		return slog.LevelDebug
	case "info":
		return slog.LevelInfo
	case "warn", "warning":
		return slog.LevelWarn
	case "error":
		return slog.LevelError
	default:
		logger.Warn("Invalid log level, using default", slog.String("key", key), slog.String("value", val), slog.String("default", fallback.String()))
		return fallback
	}
}

func configModes() (string, authflow.SMTP, string, string, string, error) {
	authMode := os.Getenv("AUTH_MODE")
	if authMode != "" && authMode != "legacy" && authMode != "lab5" {
		return "", authflow.SMTP{}, "", "", "", fmt.Errorf("AUTH_MODE must be legacy or lab5")
	}
	mail := authflow.SMTP{Host: os.Getenv("SMTP_HOST"), Port: os.Getenv("SMTP_PORT"), Username: os.Getenv("SMTP_USERNAME"), Password: os.Getenv("SMTP_PASSWORD"), From: os.Getenv("SMTP_FROM")}
	if authMode == "lab5" {
		if os.Getenv("SECRET_KEY") == "" {
			return "", authflow.SMTP{}, "", "", "", fmt.Errorf("SECRET_KEY is required for AUTH_MODE=lab5")
		}
		if err := mail.Validate(); err != nil {
			return "", authflow.SMTP{}, "", "", "", err
		}
	}
	mode, role, prefix, err := appModes()
	if err != nil {
		return "", authflow.SMTP{}, "", "", "", err
	}

	return authMode, mail, mode, role, prefix, nil
}

func appModes() (string, string, string, error) {
	mode := os.Getenv("APP_MODE")
	if mode != "" && mode != "read_write" && mode != "read_only" {
		return "", "", "", fmt.Errorf("invalid APP_MODE %q: expected read_write or read_only", mode)
	}
	role := os.Getenv("SERVICE_ROLE")
	if role != "" && role != "users" && role != "catalog" && role != "cabinets" {
		return "", "", "", fmt.Errorf("invalid SERVICE_ROLE %q: expected users, catalog or cabinets", role)
	}

	prefix := os.Getenv("APP_URL_PREFIX")
	if prefix != "" && prefix != "/mirror" {
		return "", "", "", fmt.Errorf("invalid APP_URL_PREFIX %q: expected /mirror or empty", prefix)
	}

	return mode, role, prefix, nil
}
