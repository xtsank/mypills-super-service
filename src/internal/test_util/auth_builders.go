package testutil

import (
	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/req"
)

// RegistrationBuilder supplies a valid account; tests override only relevant fields.
// Passwords are generated per fixture and never stored in feature files.
type RegistrationBuilder struct{ value req.RegisterUserDto }

func NewRegistrationBuilder() *RegistrationBuilder {
	return &RegistrationBuilder{value: req.RegisterUserDto{
		Login: "user-" + uuid.NewString(), Email: "user@example.test", Password: NewTestPassword(),
		Age: 30, Weight: 70, Allergies: []uuid.UUID{}, Illnesses: []uuid.UUID{},
	}}
}
func (b *RegistrationBuilder) WithLogin(login string) *RegistrationBuilder {
	b.value.Login = login
	return b
}
func (b *RegistrationBuilder) WithEmail(email string) *RegistrationBuilder {
	b.value.Email = email
	return b
}
func (b *RegistrationBuilder) WithPassword(password string) *RegistrationBuilder {
	b.value.Password = password
	return b
}
func (b *RegistrationBuilder) Build() *req.RegisterUserDto {
	value := b.value
	value.Allergies = append([]uuid.UUID{}, b.value.Allergies...)
	value.Illnesses = append([]uuid.UUID{}, b.value.Illnesses...)
	return &value
}

func NewTestPassword() string { return uuid.NewString() }
