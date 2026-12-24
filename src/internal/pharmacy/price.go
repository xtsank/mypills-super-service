package pharmacy

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strconv"
	"time"

	"github.com/google/uuid"
	"github.com/xtsank/mypills-super-service/src/internal/domain/restock"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
)

var (
	ErrUnavailable = apperrors.New("PHARMACY_UNAVAILABLE", "pharmacy service is unavailable or returned invalid data", http.StatusBadGateway)
	ErrUnmapped    = apperrors.New("PHARMACY_UNMAPPED", "a medicine has no pharmacy product mapping", http.StatusUnprocessableEntity)
	ErrNoStore     = apperrors.New("PHARMACY_NO_STORE", "no pharmacy has the complete list in stock", http.StatusUnprocessableEntity)
)

type Line struct {
	MedicineID   uuid.UUID `json:"medicine_id"`
	MedicineName string    `json:"medicine_name"`
	ProductID    string    `json:"product_id"`
	Quantity     int64     `json:"quantity"`
	UnitPrice    float64   `json:"unit_price"`
	Total        float64   `json:"total"`
}
type Result struct {
	StoreID  string  `json:"store_id"`
	Currency string  `json:"currency"`
	Items    []Line  `json:"items"`
	Total    float64 `json:"total"`
}
type offer struct {
	StoreID  string      `json:"store_uuid"`
	Price    json.Number `json:"price"`
	Quantity int64       `json:"available_quantity"`
}
type product struct {
	ID     string  `json:"uuid"`
	Stores []offer `json:"stores"`
}
type response struct {
	Page  int       `json:"page"`
	Pages int       `json:"quantity_pages"`
	List  []product `json:"list"`
}
type Client struct {
	BaseURL string
	Mapping map[string]string
	HTTP    *http.Client
}

func FromEnv() (*Client, error) {
	mapping := map[string]string{}
	if raw := os.Getenv("PHARMACY_PRODUCT_MAPPING"); raw != "" {
		if err := json.Unmarshal([]byte(raw), &mapping); err != nil {
			return nil, err
		}
	}
	return &Client{BaseURL: os.Getenv("PHARMACY_BASE_URL"), Mapping: mapping, HTTP: &http.Client{Timeout: 5 * time.Second}}, nil
}

// choice stores a price in kopecks, avoiding floating-point accumulation.
type choice struct{ price, quantity int64 }
type storeOffers map[string]map[string]choice

func (c *Client) Price(ctx context.Context, items []restock.Item) (*Result, error) {
	if len(items) == 0 {
		return &Result{Currency: "RUB", Items: []Line{}}, nil
	}
	quantities, err := c.quantities(items)
	if err != nil {
		return nil, err
	}
	products, err := c.fetch(ctx)
	if err != nil {
		return nil, ErrUnavailable.WithError(err)
	}
	stores, err := collectOffers(products, quantities)
	if err != nil {
		return nil, err
	}
	store, total, err := cheapest(stores, quantities)
	if err != nil {
		return nil, err
	}
	result := &Result{StoreID: store, Currency: "RUB", Items: make([]Line, 0, len(items)), Total: float64(total) / 100}
	for _, item := range items {
		id := c.Mapping[item.MedicineID.String()]
		q := int64(math.Ceil(item.DesiredQuantity))
		price := stores[store][id].price
		result.Items = append(result.Items, Line{item.MedicineID, item.MedicineName, id, q, float64(price) / 100, float64(price*q) / 100})
	}
	return result, nil
}

func (c *Client) quantities(items []restock.Item) (map[string]int64, error) {
	quantities := map[string]int64{}
	for _, item := range items {
		id := c.Mapping[item.MedicineID.String()]
		if id == "" {
			return nil, ErrUnmapped.WithSource()
		}
		n := item.DesiredQuantity
		if math.IsNaN(n) || math.IsInf(n, 0) || n <= 0 || n > 1000000 {
			return nil, apperrors.ErrInvalidInput.WithSource()
		}
		quantities[id] += int64(math.Ceil(n))
	}
	return quantities, nil
}

func parseOffer(o offer) (choice, error) {
	price, err := strconv.ParseFloat(string(o.Price), 64)
	if err != nil || math.IsNaN(price) || math.IsInf(price, 0) || price < 0 || price > 100000000 {
		return choice{}, ErrUnavailable.WithSource()
	}
	if math.Abs(price*100-math.Round(price*100)) > 0.000001 || o.StoreID == "" || o.Quantity < 0 {
		return choice{}, ErrUnavailable.WithSource()
	}
	return choice{int64(math.Round(price * 100)), o.Quantity}, nil
}

func collectOffers(products []product, quantities map[string]int64) (storeOffers, error) {
	stores := storeOffers{}
	for _, p := range products {
		if _, ok := quantities[p.ID]; !ok {
			continue
		}
		for _, o := range p.Stores {
			entry, err := parseOffer(o)
			if err != nil {
				return nil, err
			}
			if stores[o.StoreID] == nil {
				stores[o.StoreID] = map[string]choice{}
			}
			stores[o.StoreID][p.ID] = entry
		}
	}
	return stores, nil
}

func storeTotal(offers map[string]choice, quantities map[string]int64) (int64, bool, error) {
	total := int64(0)
	for id, q := range quantities {
		item, ok := offers[id]
		if !ok || item.quantity < q {
			return 0, false, nil
		}
		if item.price > (math.MaxInt64-total)/q {
			return 0, false, ErrUnavailable.WithSource()
		}
		total += item.price * q
	}
	return total, true, nil
}

func cheapest(stores storeOffers, quantities map[string]int64) (string, int64, error) {
	keys := make([]string, 0, len(stores))
	for id := range stores {
		keys = append(keys, id)
	}
	sort.Strings(keys)
	var best string
	var bestTotal int64
	for _, store := range keys {
		total, ok, err := storeTotal(stores[store], quantities)
		if err != nil {
			return "", 0, err
		}
		if ok && (best == "" || total < bestTotal) {
			best = store
			bestTotal = total
		}
	}
	if best == "" {
		return "", 0, ErrNoStore.WithSource()
	}
	return best, bestTotal, nil
}

func (c *Client) fetch(ctx context.Context) ([]product, error) {
	base, err := url.Parse(c.BaseURL)
	if err != nil || (base.Scheme != "http" && base.Scheme != "https") || base.Host == "" {
		return nil, fmt.Errorf("invalid pharmacy base URL")
	}
	base.Path += "/apt-api/api/availables-by-items"
	var all []product
	for page := 1; page <= 1000; page++ {
		data, err := c.fetchPage(ctx, base, page)
		if err != nil {
			return nil, err
		}
		all = append(all, data.List...)
		if page >= data.Pages {
			return all, nil
		}
	}
	return nil, fmt.Errorf("too many pharmacy pages")
}

func (c *Client) fetchPage(ctx context.Context, base *url.URL, page int) (response, error) {
	var data response
	q := base.Query()
	q.Set("page", strconv.Itoa(page))
	base.RawQuery = q.Encode()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base.String(), nil)
	if err != nil {
		return data, err
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return data, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return data, fmt.Errorf("pharmacy HTTP %d", resp.StatusCode)
	}
	err = json.NewDecoder(io.LimitReader(resp.Body, 4<<20)).Decode(&data)
	if err != nil || data.Page != page || data.Pages < 1 || data.Pages > 1000 || data.List == nil {
		return data, fmt.Errorf("invalid pharmacy response")
	}
	return data, nil
}
