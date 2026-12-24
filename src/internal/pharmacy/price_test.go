package pharmacy

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
	"github.com/xtsank/mypills-super-service/src/internal/domain/restock"
)

func TestPriceSelectsCheapestCompleteStoreAndRounds(t *testing.T) {
	a, b := uuid.New(), uuid.New()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		require.Equal(t, "/apt-api/api/availables-by-items", r.URL.Path)
		fmt.Fprint(w, `{"page":1,"quantity_pages":1,"list":[{"uuid":"a","stores":[{"store_uuid":"cheap","price":10.25,"available_quantity":3},{"store_uuid":"expensive","price":20,"available_quantity":10}]},{"uuid":"b","stores":[{"store_uuid":"cheap","price":5,"available_quantity":3},{"store_uuid":"expensive","price":10,"available_quantity":10}]}]}`)
	}))
	defer server.Close()
	c := Client{BaseURL: server.URL, HTTP: server.Client(), Mapping: map[string]string{a.String(): "a", b.String(): "b"}}
	result, err := c.Price(context.Background(), []restock.Item{{MedicineID: a, DesiredQuantity: 1.2}, {MedicineID: b, DesiredQuantity: 3}})
	require.NoError(t, err)
	require.Equal(t, "cheap", result.StoreID)
	require.Equal(t, 35.5, result.Total)
	require.EqualValues(t, 2, result.Items[0].Quantity)
	_, err = c.Price(context.Background(), []restock.Item{{MedicineID: a, DesiredQuantity: 11}})
	require.ErrorIs(t, err, ErrNoStore)
	_, err = c.Price(context.Background(), []restock.Item{{MedicineID: uuid.New(), DesiredQuantity: 1}})
	require.ErrorIs(t, err, ErrUnmapped)
	empty, err := c.Price(context.Background(), nil)
	require.NoError(t, err)
	require.Zero(t, empty.Total)
	require.Empty(t, empty.Items)
}

func TestPriceRejectsBadUpstream(t *testing.T) {
	id := uuid.New()
	for _, body := range []string{`invalid`, `{"page":1,"quantity_pages":1,"list":[{"uuid":"a","stores":[{"store_uuid":"x","price":-10,"available_quantity":10}]}]}`} {
		t.Run(body, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, body) }))
			defer server.Close()
			c := Client{BaseURL: server.URL, HTTP: server.Client(), Mapping: map[string]string{id.String(): "a"}}
			_, err := c.Price(context.Background(), []restock.Item{{MedicineID: id, DesiredQuantity: 1}})
			require.ErrorIs(t, err, ErrUnavailable)
		})
	}
}
