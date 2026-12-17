//go:build lab5

package e2e_test

import (
	"context"
	"crypto/tls"
	"fmt"
	"io"
	"net"
	"net/textproto"
	"os"
	"regexp"
	"time"

	"github.com/emersion/go-imap"
	"github.com/emersion/go-imap/client"
	"github.com/emersion/go-message/mail"
)

var codePattern = regexp.MustCompile(`(?m)^Code: ([0-9]{6})\r?$`)

// Read-only mailbox access: no messages are deleted or marked as read.
func emailCode(ctx context.Context, challenge string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 120*time.Second)
	defer cancel()
	host := os.Getenv("IMAP_HOST")
	c, err := client.DialWithDialerTLS(&net.Dialer{Timeout: 15 * time.Second}, net.JoinHostPort(host, os.Getenv("IMAP_PORT")), &tls.Config{ServerName: host, MinVersion: tls.VersionTLS12})
	if err != nil {
		return "", fmt.Errorf("IMAP connection failed")
	}
	defer c.Terminate()
	stop := context.AfterFunc(ctx, func() { _ = c.Terminate() })
	defer stop()
	c.Timeout = 10 * time.Second
	if err := c.Login(os.Getenv("IMAP_USERNAME"), os.Getenv("IMAP_PASSWORD")); err != nil {
		return "", fmt.Errorf("IMAP authentication failed; check app password")
	}
	if _, err := c.Select(os.Getenv("IMAP_MAILBOX"), true); err != nil {
		return "", fmt.Errorf("IMAP mailbox selection failed")
	}
	for {
		if err := ctx.Err(); err != nil {
			return "", fmt.Errorf("no matching email received within 120 seconds")
		}
		criteria := imap.NewSearchCriteria()
		criteria.Since = time.Now().Add(-24 * time.Hour)
		criteria.Header = textproto.MIMEHeader{"Subject": {challenge}, "To": {os.Getenv("E2E_EMAIL")}}
		ids, err := c.UidSearch(criteria)
		if err != nil {
			return "", fmt.Errorf("IMAP search failed")
		}
		if len(ids) > 0 {
			set := new(imap.SeqSet)
			set.AddNum(ids...)
			section := &imap.BodySectionName{Peek: true}
			messages := make(chan *imap.Message, len(ids))
			done := make(chan error, 1)
			go func() { done <- c.UidFetch(set, []imap.FetchItem{section.FetchItem()}, messages) }()
			var found string
			for msg := range messages {
				body := msg.GetBody(section)
				if body == nil {
					continue
				}
				reader, err := mail.CreateReader(body)
				if err != nil {
					continue
				}
				for {
					part, err := reader.NextPart()
					if err == io.EOF {
						break
					}
					if err != nil {
						break
					}
					data, err := io.ReadAll(io.LimitReader(part.Body, 64*1024))
					if err != nil {
						continue
					}
					if match := codePattern.FindSubmatch(data); len(match) == 2 {
						found = string(match[1])
					}
				}
			}
			if err := <-done; err != nil {
				return "", fmt.Errorf("IMAP fetch failed")
			}
			if found != "" {
				return found, nil
			}
		}
		select {
		case <-ctx.Done():
			return "", fmt.Errorf("no matching email received within 120 seconds")
		case <-time.After(2 * time.Second):
		}
	}
}
