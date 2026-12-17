package testutil

import (
	"context"
	"os"
	"testing"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/stretchr/testify/require"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	pgDB "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
)

func OpenAuthTestDB(t *testing.T) *sqlx.DB {
	t.Helper()
	require.Equal(t, "mypills_testing_lab5", os.Getenv("DB_NAME"), "Auth fixtures require the isolated Lab5 database")
	db, err := sqlx.Open("pgx", pgDB.ConnectionString(&config.Config{
		DBHost: os.Getenv("DB_HOST"), DBPort: os.Getenv("DB_PORT"), DBName: os.Getenv("DB_NAME"), DBUser: os.Getenv("DB_USER"), DBPassword: os.Getenv("DB_PASSWORD"),
	}))
	// Driver errors can contain the connection string; don't report credentials.
	require.True(t, err == nil, "Cannot open isolated Lab5 database")
	t.Cleanup(func() { require.NoError(t, db.Close()) })
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	require.True(t, db.PingContext(ctx) == nil, "Cannot connect to isolated Lab5 database")
	return db
}

func DeleteAuthTestUser(t *testing.T, db *sqlx.DB, login string) {
	t.Helper()
	require.Equal(t, "mypills_testing_lab5", os.Getenv("DB_NAME"))
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_, err := db.ExecContext(ctx, `DELETE FROM users WHERE login=$1`, login)
	require.NoError(t, err, "Technical user cleanup failed")
}

func ExpireAuthPassword(t *testing.T, db *sqlx.DB, userID string) {
	t.Helper()
	require.Equal(t, "mypills_testing_lab5", os.Getenv("DB_NAME"))
	result, err := db.Exec(`UPDATE users SET password_changed_at=now()-interval '91 days' WHERE id=$1`, userID)
	require.NoError(t, err)
	rows, err := result.RowsAffected()
	require.NoError(t, err)
	require.EqualValues(t, 1, rows)
}

func ExpireAuthCode(t *testing.T, db *sqlx.DB, challengeID string) {
	t.Helper()
	require.Equal(t, "mypills_testing_lab5", os.Getenv("DB_NAME"))
	result, err := db.Exec(`UPDATE auth_challenges SET expires_at=now()-interval '1 second' WHERE id=$1`, challengeID)
	require.NoError(t, err)
	rows, err := result.RowsAffected()
	require.NoError(t, err)
	require.EqualValues(t, 1, rows)
}
