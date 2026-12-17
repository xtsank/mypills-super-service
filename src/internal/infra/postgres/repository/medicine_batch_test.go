package repository_test

import (
	"context"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	testutil "github.com/xtsank/mypills-super-service/src/internal/test_util"
)

func TestMedicineBatchPreservesRelationsAndReflectsUpdates(t *testing.T) {
	repo := testutil.NewMedicineRepository(t)
	ctx := context.Background()
	illness := uuid.New()
	first := testutil.NewMedicineBuilder().WithID(uuid.New()).WithName("First").
		WithRecommendations([]uuid.UUID{illness}).
		WithSubstances([]medicine.ActiveSubstance{{ID: uuid.New(), Concentration: 2}}).
		WithDosages([]medicine.DosageRule{{ID: uuid.New(), ValueFrom: 1, ValueTo: 99,
			Type: medicine.ByAge, DosageValue: 1, NumberOfDosesPerDay: 2}}).Build()
	first.Contraindications = []uuid.UUID{uuid.New()}
	second := testutil.NewMedicineBuilder().WithID(uuid.New()).WithName("Second").
		WithRecommendations([]uuid.UUID{illness}).Build()
	unrelated := testutil.NewMedicineBuilder().WithID(uuid.New()).WithName("Other").Build()
	testutil.SeedMedicines(t, repo, first, second, unrelated)
	assertResults := func() {
		items, err := repo.FindByIllness(ctx, illness)
		require.NoError(t, err)
		require.Len(t, items, 2)
		for _, got := range items {
			want, err := repo.FindByID(ctx, got.ID)
			require.NoError(t, err)
			require.Equal(t, want, got, "batch must match single-item loading, including empty arrays")
		}
	}
	assertResults()
	first.Substances[0].Concentration = 7
	require.NoError(t, repo.Update(ctx, first))
	assertResults()
	items, err := repo.FindByIllness(ctx, uuid.New())
	require.NoError(t, err)
	require.NotNil(t, items)
	require.Empty(t, items)
	canceled, cancel := context.WithCancel(ctx)
	cancel()
	_, err = repo.FindByIllness(canceled, illness)
	require.Error(t, err)
}
