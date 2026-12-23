package interservice

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/dictionary"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

// ReadClient calls the private v1 read contract. BaseURL points at a service
// group, not the public gateway.
type ReadClient struct {
	BaseURL, Token string
	HTTP           Client
}

type HTTPError struct{ StatusCode int }

func (e *HTTPError) Error() string { return fmt.Sprintf("service returned HTTP %d", e.StatusCode) }

func (c ReadClient) get(ctx context.Context, path string, q url.Values, dst any) error {
	base, err := url.Parse(c.BaseURL)
	if err != nil || base.Host == "" || (base.Scheme != "http" && base.Scheme != "https") {
		return fmt.Errorf("invalid service address")
	}
	base.Path = strings.TrimRight(base.Path, "/") + "/internal/v1/" + path
	base.RawQuery = q.Encode()
	ctx, span := otel.Tracer("mypills/interservice").Start(ctx, "GET "+path, trace.WithSpanKind(trace.SpanKindClient))
	defer span.End()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base.String(), nil)
	if err != nil {
		return err
	}
	req.Header.Set("X-Internal-Token", c.Token)
	otel.GetTextMapPropagator().Inject(ctx, propagation.HeaderCarrier(req.Header))
	response, err := c.HTTP.Do(req)
	if err != nil {
		span.RecordError(err)
		span.SetStatus(codes.Error, "request failed")
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		span.SetStatus(codes.Error, "service returned non-success status")
		return &HTTPError{StatusCode: response.StatusCode}
	}
	if err := json.NewDecoder(response.Body).Decode(dst); err != nil {
		return fmt.Errorf("invalid service response: %w", err)
	}
	return nil
}

func (c ReadClient) Profile(ctx context.Context, id uuid.UUID) (*Profile, error) {
	var p Profile
	if err := c.get(ctx, "profiles/"+id.String(), nil, &p); err != nil {
		return nil, err
	}
	return &p, nil
}
func (c ReadClient) MedicinesByIllness(ctx context.Context, id uuid.UUID) ([]*medicine.Medicine, error) {
	var items []*medicine.Medicine
	if err := c.get(ctx, "medicines", url.Values{"illness_id": {id.String()}}, &items); err != nil {
		return nil, err
	}
	return items, nil
}
func (c ReadClient) Medicines(ctx context.Context, ids []uuid.UUID) ([]*medicine.Medicine, error) {
	if len(ids) == 0 {
		return []*medicine.Medicine{}, nil
	}
	if len(ids) > 100 {
		return nil, fmt.Errorf("at most 100 medicine ids per request")
	}
	q := url.Values{}
	for _, id := range ids {
		q.Add("id", id.String())
	}
	var items []*medicine.Medicine
	if err := c.get(ctx, "medicines/batch", q, &items); err != nil {
		return nil, err
	}
	return items, nil
}
func (c ReadClient) Units(ctx context.Context) ([]dictionary.Item, error) {
	var items []dictionary.Item
	if err := c.get(ctx, "units", nil, &items); err != nil {
		return nil, err
	}
	return items, nil
}

func (c ReadClient) Illnesses(ctx context.Context) ([]dictionary.Item, error) {
	var items []dictionary.Item
	if err := c.get(ctx, "illnesses", nil, &items); err != nil {
		return nil, err
	}
	return items, nil
}
func (c ReadClient) Substances(ctx context.Context) ([]dictionary.Item, error) {
	var items []dictionary.Item
	if err := c.get(ctx, "substances", nil, &items); err != nil {
		return nil, err
	}
	return items, nil
}
