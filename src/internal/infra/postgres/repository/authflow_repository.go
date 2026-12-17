package repository

import (
	"context"
	"database/sql"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jmoiron/sqlx"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/authflow"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
)

type AuthFlowStore struct{ DB *sqlx.DB }

func NewAuthFlowStore(i do.Injector) (authflow.Store, error) {
	return &AuthFlowStore{DB: do.MustInvoke[*sqlx.DB](i)}, nil
}
func (s *AuthFlowStore) Session(ctx context.Context, id uuid.UUID) (*authflow.State, error) {
	var state authflow.State
	err := s.DB.GetContext(ctx, &state, `SELECT auth_version,auth_locked,password_changed_at FROM users WHERE id=$1`, id)
	return &state, err
}

type authFlowTx struct {
	ctx   context.Context
	tx    *sqlx.Tx
	owner uuid.UUID
}

func (s *AuthFlowStore) Owner(ctx context.Context, id uuid.UUID) (uuid.UUID, error) {
	var owner uuid.UUID
	err := s.DB.GetContext(ctx, &owner, `SELECT user_id FROM auth_challenges WHERE id=$1`, id)
	if errors.Is(err, sql.ErrNoRows) {
		return uuid.Nil, authflow.ErrCode
	}
	return owner, err
}

func (s *AuthFlowStore) WithUser(ctx context.Context, login string, id uuid.UUID, fn func(*authflow.State, authflow.Transaction) error) error {
	tx, err := s.DB.BeginTxx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var state authflow.State
	query := `SELECT id,login,email,password,is_admin,auth_failed_attempts,auth_locked,password_changed_at,auth_version FROM users WHERE id=$1 FOR UPDATE`
	var key any = id
	if login != "" {
		query = `SELECT id,login,email,password,is_admin,auth_failed_attempts,auth_locked,password_changed_at,auth_version FROM users WHERE login=$1 FOR UPDATE`
		key = login
	}
	if err := tx.GetContext(ctx, &state, query, key); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return apperrors.ErrInvalidCredentials
		}
		return err
	}
	actionErr := fn(&state, &authFlowTx{ctx: ctx, tx: tx, owner: state.ID})
	if actionErr != nil {
		var appErr *apperrors.AppError
		if !errors.As(actionErr, &appErr) || appErr.HTTPStatus >= 500 {
			return actionErr
		}
	}
	_, err = tx.ExecContext(ctx, `UPDATE users SET password=$2,auth_failed_attempts=$3,auth_locked=$4,password_changed_at=$5,auth_version=$6 WHERE id=$1`, state.ID, state.Password, state.Failed, state.Locked, state.Changed, state.Version)
	if err != nil {
		return err
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	return actionErr
}

func (t *authFlowTx) Challenge(id uuid.UUID) (*authflow.Challenge, error) {
	var c authflow.Challenge
	err := t.tx.GetContext(t.ctx, &c, `SELECT id,purpose,code_digest,created_at,expires_at,attempts,used,auth_version FROM auth_challenges WHERE id=$1 AND user_id=$2`, id, t.owner)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	return &c, err
}
func (t *authFlowTx) SaveChallenge(c *authflow.Challenge) error {
	_, err := t.tx.ExecContext(t.ctx, `INSERT INTO auth_challenges(id,user_id,purpose,code_digest,created_at,expires_at,attempts,used,auth_version) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(id) DO UPDATE SET attempts=EXCLUDED.attempts,used=EXCLUDED.used`, c.ID, t.owner, c.Purpose, c.Digest, c.Created, c.Expires, c.Attempts, c.Used, c.Version)
	return err
}
func (t *authFlowTx) Issue(c *authflow.Challenge) error {
	var count int
	var last sql.NullTime
	if err := t.tx.QueryRowxContext(t.ctx, `SELECT count(*),max(created_at) FROM auth_challenges WHERE user_id=$1 AND purpose=$2 AND created_at>$3 AND auth_version=$4`, t.owner, c.Purpose, c.Created.Add(-15*time.Minute), c.Version).Scan(&count, &last); err != nil {
		return err
	}
	if count >= 5 || (last.Valid && c.Created.Sub(last.Time) < time.Minute) {
		return authflow.ErrRate
	}
	if _, err := t.tx.ExecContext(t.ctx, `UPDATE auth_challenges SET used=true WHERE user_id=$1 AND purpose=$2`, t.owner, c.Purpose); err != nil {
		return err
	}
	return t.SaveChallenge(c)
}
func (t *authFlowTx) Invalidate() error {
	_, err := t.tx.ExecContext(t.ctx, `UPDATE auth_challenges SET used=true WHERE user_id=$1`, t.owner)
	return err
}
