// Package authflow implements the Lab 5 authentication state machine.
package authflow

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"math/big"
	"time"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

const PasswordLifetime = 90 * 24 * time.Hour
const CodeLifetime = 5 * time.Minute
const MaxAttempts = 5

var (
	ErrLocked = apperrors.New("ACCOUNT_LOCKED", "Вход заблокирован. Восстановите доступ через почту.", 423)
	ErrCode   = apperrors.New("INVALID_CODE", "Код неверен, просрочен или уже использован.", 401)
	ErrRate   = apperrors.New("MAIL_RATE_LIMIT", "Повторите запрос письма через минуту.", 429)
	ErrMail   = apperrors.New("MAIL_UNAVAILABLE", "Не удалось отправить письмо. Повторите запрос позже.", 503)
)

type State struct {
	ID       uuid.UUID `db:"id"`
	Login    string    `db:"login"`
	Email    string    `db:"email"`
	Password string    `db:"password"`
	IsAdmin  bool      `db:"is_admin"`
	Failed   int       `db:"auth_failed_attempts"`
	Locked   bool      `db:"auth_locked"`
	Changed  time.Time `db:"password_changed_at"`
	Version  int       `db:"auth_version"`
}

type Challenge struct {
	ID       uuid.UUID `db:"id"`
	Purpose  string    `db:"purpose"`
	Digest   string    `db:"code_digest"`
	Expires  time.Time `db:"expires_at"`
	Created  time.Time `db:"created_at"`
	Attempts int       `db:"attempts"`
	Used     bool      `db:"used"`
	Version  int       `db:"auth_version"`
}

// Store serializes all operations for one user. Expected 4xx errors commit
// failed-attempt counters; internal errors roll the entire operation back.
type Store interface {
	WithUser(context.Context, string, uuid.UUID, func(*State, Transaction) error) error
	Owner(context.Context, uuid.UUID) (uuid.UUID, error)
	Session(context.Context, uuid.UUID) (*State, error)
}
type Transaction interface {
	Challenge(uuid.UUID) (*Challenge, error)
	SaveChallenge(*Challenge) error
	Issue(*Challenge) error
	Invalidate() error
}
type Hasher interface {
	Hash(string) (string, error)
	Compare(string, string) error
}
type Sender interface {
	Send(context.Context, string, uuid.UUID, string, string) error
}

type Service struct {
	Store  Store
	Hasher Hasher
	Sender Sender
	Secret []byte
	Now    func() time.Time
	Users  user.IUserRepository
	Token  func(uuid.UUID, bool, int) (string, error)
}

func (s *Service) digest(id uuid.UUID, code string) string {
	m := hmac.New(sha256.New, s.Secret)
	fmt.Fprintf(m, "%s:%s", id, code)
	return hex.EncodeToString(m.Sum(nil))
}

func (s *Service) issue(ctx context.Context, u *State, tx Transaction, purpose string) (*res.AuthResDto, error) {
	n, err := rand.Int(rand.Reader, big.NewInt(1000000))
	if err != nil {
		return nil, err
	}
	code := fmt.Sprintf("%06d", n.Int64())
	c := &Challenge{ID: uuid.New(), Purpose: purpose, Created: s.Now(), Expires: s.Now().Add(CodeLifetime), Version: u.Version}
	c.Digest = s.digest(c.ID, code)
	if err := tx.Issue(c); err != nil {
		return nil, err
	}
	if err := s.Sender.Send(ctx, u.Email, c.ID, purpose, code); err != nil {
		return nil, ErrMail
	}
	return &res.AuthResDto{ChallengeID: c.ID.String(), Next: "code_required"}, nil
}

func (s *Service) Login(ctx context.Context, login, password string) (*res.AuthResDto, error) {
	var result *res.AuthResDto
	err := s.Store.WithUser(ctx, login, uuid.Nil, func(u *State, tx Transaction) error {
		if u.Locked {
			return ErrLocked
		}
		if s.Hasher.Compare(u.Password, password) != nil {
			u.Failed++
			if u.Failed >= MaxAttempts {
				u.Locked = true
				return ErrLocked
			}
			return apperrors.ErrInvalidCredentials
		}
		var err error
		result, err = s.issue(ctx, u, tx, "login")
		return err
	})
	return result, err
}

func (s *Service) Recover(ctx context.Context, login string) (*res.AuthResDto, error) {
	var result *res.AuthResDto
	err := s.Store.WithUser(ctx, login, uuid.Nil, func(u *State, tx Transaction) error {
		var err error
		result, err = s.issue(ctx, u, tx, "recovery")
		return err
	})
	if err == apperrors.ErrInvalidCredentials {
		return &res.AuthResDto{ChallengeID: uuid.NewString(), Next: "code_required"}, nil
	}
	return result, err
}

// Verify consumes an email code. Expired-password and recovery flows receive
// a distinct random, single-use grant usable only by ChangePassword.
func (s *Service) Verify(ctx context.Context, id uuid.UUID, code string, owner uuid.UUID) (*res.AuthResDto, error) {
	var result *res.AuthResDto
	var authenticated *State
	err := s.Store.WithUser(ctx, "", owner, func(u *State, tx Transaction) error {
		c, err := tx.Challenge(id)
		if err != nil {
			return err
		}
		if !s.validChallenge(c, u) {
			return ErrCode
		}
		if c.Purpose == "login" && u.Locked {
			return ErrLocked
		}
		if err := s.consumeCode(tx, c, id, code); err != nil {
			return err
		}

		if s.needsPasswordChange(c, u) {
			grant := &Challenge{ID: uuid.New(), Purpose: "password_change", Created: s.Now(), Expires: s.Now().Add(CodeLifetime), Version: u.Version}
			if err := tx.SaveChallenge(grant); err != nil {
				return err
			}
			result = &res.AuthResDto{ChallengeID: grant.ID.String(), Next: "password_change_required"}
			return nil
		}
		u.Failed = 0
		copy := *u
		authenticated = &copy
		return nil
	})
	if err != nil {
		return nil, err
	}
	if authenticated != nil {
		return s.authenticatedResult(ctx, authenticated)
	}
	return result, nil
}

func (s *Service) ChangePassword(ctx context.Context, id, owner uuid.UUID, password string) error {
	if err := user.ValidatePassword(password); err != nil {
		return err
	}
	return s.Store.WithUser(ctx, "", owner, func(u *State, tx Transaction) error {
		c, err := tx.Challenge(id)
		if err != nil {
			return err
		}
		if c == nil || c.Purpose != "password_change" || c.Used || !s.Now().Before(c.Expires) || c.Version != u.Version {
			return ErrCode
		}
		if s.Hasher.Compare(u.Password, password) == nil {
			return apperrors.New("PASSWORD_UNCHANGED", "Новый пароль должен отличаться от текущего.", 400)
		}
		hash, err := s.Hasher.Hash(password)
		if err != nil {
			return err
		}
		u.Password, u.Changed, u.Failed, u.Locked = hash, s.Now(), 0, false
		u.Version++
		return tx.Invalidate()
	})
}

func (s *Service) validChallenge(c *Challenge, u *State) bool {
	return c != nil && c.Purpose != "password_change" && !c.Used && c.Attempts < MaxAttempts && s.Now().Before(c.Expires) && c.Version == u.Version
}
func (s *Service) validCode(c *Challenge, id uuid.UUID, code string) bool {
	return len(code) == 6 && hmac.Equal([]byte(c.Digest), []byte(s.digest(id, code)))
}
func (s *Service) needsPasswordChange(c *Challenge, u *State) bool {
	return c.Purpose == "recovery" || !s.Now().Before(u.Changed.Add(PasswordLifetime))
}

func (s *Service) authenticatedResult(ctx context.Context, authenticated *State) (*res.AuthResDto, error) {
	u, err := s.Users.FindByID(ctx, authenticated.ID)
	if err != nil {
		return nil, err
	}
	// Sign with the version captured while consuming the code: a concurrent
	// password reset must not turn this old authentication into a new session.
	token, err := s.Token(authenticated.ID, authenticated.IsAdmin, authenticated.Version)
	if err != nil {
		return nil, err
	}
	return res.NewAuthResDto(u, token), nil
}

func (s *Service) consumeCode(tx Transaction, c *Challenge, id uuid.UUID, code string) error {
	if !s.validCode(c, id, code) {
		c.Attempts++
		if err := tx.SaveChallenge(c); err != nil {
			return err
		}
		return ErrCode
	}
	c.Used = true
	if err := tx.SaveChallenge(c); err != nil {
		return err
	}
	return nil
}
