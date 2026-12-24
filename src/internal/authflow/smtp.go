package authflow

import (
	"context"
	"crypto/tls"
	"fmt"
	"net"
	"net/mail"
	"strings"
	"time"

	"github.com/emersion/go-sasl"
	"github.com/emersion/go-smtp"
	"github.com/google/uuid"
)

type SMTP struct{ Host, Port, Username, Password, From string }

func (s SMTP) Validate() error {
	if s.Host == "" || (s.Port != "587" && s.Port != "465") || s.Username == "" || s.Password == "" {
		return fmt.Errorf("SMTP_HOST, SMTP_PORT (587 or 465), SMTP_USERNAME and SMTP_PASSWORD are required for AUTH_MODE=lab5")
	}
	if _, err := mail.ParseAddress(s.From); err != nil || strings.ContainsAny(s.From, "\r\n") {
		return fmt.Errorf("SMTP_FROM must be a valid email address")
	}
	return nil
}

func (s SMTP) Send(ctx context.Context, to string, id uuid.UUID, purpose, code string) error {
	ctx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	if strings.ContainsAny(to, "\r\n") {
		return fmt.Errorf("invalid recipient")
	}
	addr, err := mail.ParseAddress(to)
	if err != nil {
		return err
	}
	from, err := mail.ParseAddress(s.From)
	if err != nil {
		return err
	}
	dialer := &net.Dialer{Timeout: 15 * time.Second}
	conn, err := dialer.DialContext(ctx, "tcp", net.JoinHostPort(s.Host, s.Port))
	if err != nil {
		return err
	}
	defer conn.Close()
	rawConn := conn
	stop := context.AfterFunc(ctx, func() { _ = rawConn.Close() })
	defer stop()
	deadline := time.Now().Add(20 * time.Second)
	if d, ok := ctx.Deadline(); ok && d.Before(deadline) {
		deadline = d
	}
	if err := conn.SetDeadline(deadline); err != nil {
		return err
	}
	client, err := s.connectSMTP(ctx, conn)
	if err != nil {
		return err
	}
	defer client.Close()
	client.CommandTimeout = 15 * time.Second
	client.SubmissionTimeout = 15 * time.Second
	if err := s.submit(client, from.Address, addr.Address, id, purpose, code); err != nil {
		return err
	}
	return client.Quit()
}

func (s SMTP) submit(client *smtp.Client, from, to string, id uuid.UUID, purpose, code string) error {
	if err := client.Auth(sasl.NewPlainClient("", s.Username, s.Password)); err != nil {
		return err
	}
	if err := client.Mail(from, nil); err != nil {
		return err
	}
	if err := client.Rcpt(to, nil); err != nil {
		return err
	}
	w, err := client.Data()
	if err != nil {
		return err
	}
	_, err = fmt.Fprintf(w, "From: %s\r\nTo: %s\r\nSubject: MyPills %s %s\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\nMyPills %s\r\nChallenge: %s\r\nCode: %s\r\nValid for 5 minutes.\r\n", s.From, to, purpose, id, purpose, id, code)
	if err != nil {
		return err
	}
	if err := w.Close(); err != nil {
		return err
	}
	return nil
}

func (s SMTP) connectSMTP(ctx context.Context, conn net.Conn) (*smtp.Client, error) {
	tlsCfg := &tls.Config{ServerName: s.Host, MinVersion: tls.VersionTLS12}
	if s.Port == "465" {
		tlsConn := tls.Client(conn, tlsCfg)
		if err := tlsConn.HandshakeContext(ctx); err != nil {
			return nil, err
		}
		conn = tlsConn
	}
	var client *smtp.Client
	var err error
	if s.Port == "587" {
		client, err = smtp.NewClientStartTLS(conn, tlsCfg)
		if err != nil {
			return nil, err
		}
	} else {
		client = smtp.NewClient(conn)
	}
	return client, nil
}
