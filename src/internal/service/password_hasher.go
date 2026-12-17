package service

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"fmt"
	"os"
	"sync"
	"time"

	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/errors"
	"golang.org/x/crypto/bcrypt"
)

type IPasswordHasher interface {
	Hash(password string) (string, error)
	Compare(hash, password string) error
}

const passwordCacheCapacity = 4096

type BcryptHasher struct {
	mu       sync.Mutex
	ttl      time.Duration
	key      [32]byte
	verified map[[32]byte]time.Time
	now      func() time.Time
}

func NewBcryptHasher(i do.Injector) (IPasswordHasher, error) {
	hasher := &BcryptHasher{now: time.Now}
	if value := os.Getenv("AUTH_PASSWORD_CACHE_TTL"); value != "" {
		ttl, err := time.ParseDuration(value)
		if err != nil || ttl < 0 || ttl > time.Minute {
			return nil, fmt.Errorf("AUTH_PASSWORD_CACHE_TTL must be a duration from 0s to 1m")
		}
		hasher.ttl = ttl
	}
	if hasher.ttl > 0 {
		if _, err := rand.Read(hasher.key[:]); err != nil {
			return nil, err
		}
		hasher.verified = make(map[[32]byte]time.Time)
	}
	return hasher, nil
}

func (b *BcryptHasher) Hash(password string) (string, error) {
	bytes, err := bcrypt.GenerateFromPassword([]byte(password), bcrypt.DefaultCost)
	if err != nil {
		return "", errors.ErrInternal.WithError(err)
	}
	return string(bytes), err
}

func (b *BcryptHasher) Compare(hash, password string) error {
	if b.ttl == 0 {
		return bcrypt.CompareHashAndPassword([]byte(hash), []byte(password))
	}
	// Key the successful result by both the current DB hash and supplied password.
	// Only a process-keyed digest is retained, never plaintext credentials or tokens.
	mac := hmac.New(sha256.New, b.key[:])
	mac.Write([]byte(hash))
	mac.Write([]byte{0})
	mac.Write([]byte(password))
	var key [32]byte
	copy(key[:], mac.Sum(nil))
	b.mu.Lock()
	expires, ok := b.verified[key]
	b.mu.Unlock()
	if ok && b.now().Before(expires) {
		return nil
	}
	if err := bcrypt.CompareHashAndPassword([]byte(hash), []byte(password)); err != nil {
		return err
	}
	b.remember(key)
	return nil
}

func (b *BcryptHasher) remember(key [32]byte) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if len(b.verified) >= passwordCacheCapacity {
		// Bound memory even with many distinct successful credentials.
		for old := range b.verified {
			delete(b.verified, old)
			break
		}
	}
	b.verified[key] = b.now().Add(b.ttl)
}
