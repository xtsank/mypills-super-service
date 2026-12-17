package service

import (
	"encoding/binary"
	"sync"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"golang.org/x/crypto/bcrypt"
)

func TestPasswordVerificationCache(t *testing.T) {
	t.Setenv("AUTH_PASSWORD_CACHE_TTL", "30s")
	hasher, err := NewBcryptHasher(nil)
	require.NoError(t, err)
	h := hasher.(*BcryptHasher)
	now := time.Now()
	h.now = func() time.Time { return now }
	hash, err := h.Hash("correct-password")
	require.NoError(t, err)
	cost, err := bcrypt.Cost([]byte(hash))
	require.NoError(t, err)
	require.Equal(t, bcrypt.DefaultCost, cost)
	require.NoError(t, h.Compare(hash, "correct-password"))
	require.Len(t, h.verified, 1)
	require.NoError(t, h.Compare(hash, "correct-password"))
	require.Error(t, h.Compare(hash, "wrong-password"))
	require.Len(t, h.verified, 1, "failed checks must not be cached")
	newHash, err := h.Hash("new-password")
	require.NoError(t, err)
	require.Error(t, h.Compare(newHash, "correct-password"), "current DB hash invalidates the old password")
	require.NoError(t, h.Compare(newHash, "new-password"))
	now = now.Add(31 * time.Second)
	require.NoError(t, h.Compare(hash, "correct-password"))
	// The expiry must have been renewed by a new bcrypt check, not an expired hit.
	foundRenewed := false
	for _, expires := range h.verified {
		foundRenewed = foundRenewed || expires.After(now)
	}
	require.True(t, foundRenewed)
}

func TestPasswordCacheBoundAndConcurrentAccess(t *testing.T) {
	t.Setenv("AUTH_PASSWORD_CACHE_TTL", "30s")
	hasher, err := NewBcryptHasher(nil)
	require.NoError(t, err)
	h := hasher.(*BcryptHasher)
	hash, err := h.Hash("password")
	require.NoError(t, err)
	require.NoError(t, h.Compare(hash, "password"))
	h.verified = make(map[[32]byte]time.Time) // Exercise concurrent cache misses and writes.
	var workers sync.WaitGroup
	results := make(chan error, 10)
	for i := 0; i < 10; i++ {
		workers.Add(1)
		go func() { defer workers.Done(); results <- h.Compare(hash, "password") }()
	}
	workers.Wait()
	close(results)
	for err := range results {
		require.NoError(t, err)
	}
	for i := 0; i < passwordCacheCapacity+20; i++ {
		var key [32]byte
		binary.LittleEndian.PutUint64(key[:], uint64(i))
		h.remember(key)
	}
	require.Len(t, h.verified, passwordCacheCapacity)
}

func TestPasswordCacheDisabledByDefaultAndValidatesTTL(t *testing.T) {
	t.Setenv("AUTH_PASSWORD_CACHE_TTL", "")
	hasher, err := NewBcryptHasher(nil)
	require.NoError(t, err)
	h := hasher.(*BcryptHasher)
	require.Zero(t, h.ttl)
	require.Nil(t, h.verified)
	for _, value := range []string{"-1s", "2m", "invalid"} {
		t.Setenv("AUTH_PASSWORD_CACHE_TTL", value)
		_, err := NewBcryptHasher(nil)
		require.Error(t, err)
	}
}

func BenchmarkPasswordCompareRepeated(b *testing.B) {
	for _, ttl := range []string{"0s", "30s"} {
		b.Run(ttl, func(b *testing.B) {
			b.Setenv("AUTH_PASSWORD_CACHE_TTL", ttl)
			hasher, err := NewBcryptHasher(nil)
			if err != nil {
				b.Fatal(err)
			}
			hash, err := hasher.Hash("synthetic-benchmark-password")
			if err != nil {
				b.Fatal(err)
			}
			if err := hasher.Compare(hash, "synthetic-benchmark-password"); err != nil {
				b.Fatal(err)
			}
			b.ResetTimer()
			for i := 0; i < b.N; i++ {
				if err := hasher.Compare(hash, "synthetic-benchmark-password"); err != nil {
					b.Fatal(err)
				}
			}
		})
	}
}
