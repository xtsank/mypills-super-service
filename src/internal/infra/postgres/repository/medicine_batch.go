package repository

import (
	"context"

	"github.com/google/uuid"
	"github.com/jmoiron/sqlx"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	appErrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/entity"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
)

type medicineIllness struct {
	MedicineID uuid.UUID `db:"medicine_id"`
	IllnessID  uuid.UUID `db:"illness_id"`
}

// hydrateMedicines loads each relation once for the whole result, preserving base order.
// No cache: catalog edits are visible on the next request.
func (r *PostgresMedicineRepository) hydrateMedicines(ctx context.Context, bases []entity.MedicineEntity) ([]*medicine.Medicine, error) {
	result := make([]*medicine.Medicine, 0, len(bases))
	if len(bases) == 0 {
		return result, nil
	}
	ids := make([]uuid.UUID, len(bases))
	for i, base := range bases {
		ids[i] = base.ID
	}

	var substances []entity.MedicineSubstanceEntity
	var dosages []entity.DosageEntity
	var contra, recommendations []medicineIllness
	for _, batch := range []struct {
		dest  any
		query string
	}{
		{&substances, queries.Medicine.BatchSubstances},
		{&dosages, queries.Medicine.BatchDosages},
		{&contra, queries.Medicine.BatchContraindications},
		{&recommendations, queries.Medicine.BatchRecommendations},
	} {
		if err := r.selectMedicineBatch(ctx, ids, batch.dest, batch.query); err != nil {
			return nil, err
		}
	}
	substancesByID := make(map[uuid.UUID][]medicine.ActiveSubstance)
	for _, s := range substances {
		substancesByID[s.MedicineId] = append(substancesByID[s.MedicineId], medicine.ActiveSubstance{ID: s.SubstanceId, Concentration: s.Concentration})
	}
	dosagesByID := make(map[uuid.UUID][]medicine.DosageRule)
	for _, d := range dosages {
		dosagesByID[d.MedicineId] = append(dosagesByID[d.MedicineId], medicine.DosageRule{
			ID: d.ID, ValueFrom: d.ValueFrom, ValueTo: d.ValueTo, Type: medicine.DosageType(d.DosageType),
			DosageValue: d.DosageValue, NumberOfDosesPerDay: d.NumberOfDosesPerDay,
		})
	}
	contraByID, recommendationsByID := make(map[uuid.UUID][]uuid.UUID), make(map[uuid.UUID][]uuid.UUID)
	for _, link := range contra {
		contraByID[link.MedicineID] = append(contraByID[link.MedicineID], link.IllnessID)
	}
	for _, link := range recommendations {
		recommendationsByID[link.MedicineID] = append(recommendationsByID[link.MedicineID], link.IllnessID)
	}
	return buildHydratedMedicines(bases, substancesByID, dosagesByID, contraByID, recommendationsByID)
}

func buildHydratedMedicines(bases []entity.MedicineEntity, substancesByID map[uuid.UUID][]medicine.ActiveSubstance, dosagesByID map[uuid.UUID][]medicine.DosageRule, contraByID, recommendationsByID map[uuid.UUID][]uuid.UUID) ([]*medicine.Medicine, error) {
	result := make([]*medicine.Medicine, 0, len(bases))
	for _, base := range bases {
		subs, doses := substancesByID[base.ID], dosagesByID[base.ID]
		c, rec := contraByID[base.ID], recommendationsByID[base.ID]
		if subs == nil {
			subs = []medicine.ActiveSubstance{}
		}
		if doses == nil {
			doses = []medicine.DosageRule{}
		}
		if c == nil {
			c = []uuid.UUID{}
		}
		if rec == nil {
			rec = []uuid.UUID{}
		}
		item, err := medicine.NewMedicine(base.ID, base.Name, base.ExpireTime, base.IsPrescription,
			base.MethodOfApplication, base.EffectOnPregnant, base.EffectOnDriver, base.FormId, base.UnitId,
			subs, doses, c, rec)
		if err != nil {
			return nil, err
		}
		result = append(result, item)
	}
	return result, nil
}

func (r *PostgresMedicineRepository) selectMedicineBatch(ctx context.Context, ids []uuid.UUID, dest any, query string) error {
	query, args, err := sqlx.In(query, ids)
	if err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	if err := r.db.SelectContext(ctx, dest, sqlx.Rebind(sqlx.DOLLAR, query), args...); err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	return nil
}
