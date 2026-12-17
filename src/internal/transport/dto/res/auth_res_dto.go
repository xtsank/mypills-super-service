package res

import (
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
)

type AuthResDto struct {
	Token       string         `json:"token,omitempty"`
	ChallengeID string         `json:"challenge_id,omitempty"`
	Next        string         `json:"next,omitempty"`
	User        *ProfileResDto `json:"user,omitempty"`
}

func NewAuthResDto(u *user.User, token string) *AuthResDto {
	return &AuthResDto{
		Token: token,
		User:  NewProfileResDto(u),
	}
}
