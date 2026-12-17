package repository

import (
	"context"
	"database/sql"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/domain/cabinet_item"
	appErrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	pgDB "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/entity"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
)

type PostgresLegacyCabinetItemRepository struct {
	db *pgDB.ObservedDB
}

func NewPostgresLegacyCabinetItemRepository(i do.Injector) (cabinet_item.ICabinetItemRepository, error) {
	db := do.MustInvoke[*pgDB.ObservedDB](i)
	return &PostgresLegacyCabinetItemRepository{db: db}, nil
}

func (r *PostgresLegacyCabinetItemRepository) FindByUserID(ctx context.Context, userID uuid.UUID) ([]*cabinet_item.CabinetItem, error) {
	var ents []entity.CabinetItemEntity
	query := queries.CabinetItem.SelectByUserID

	err := r.db.SelectContext(ctx, &ents, query, userID)
	if err != nil {
		return nil, appErrors.ErrInternal.WithError(err)
	}

	res := make([]*cabinet_item.CabinetItem, len(ents))
	for i, ent := range ents {
		res[i], err = cabinet_item.NewCabinetItem(ent.ID, ent.UserID, ent.MedicineID, ent.DateOfManufacture, ent.Quantity)
		if err != nil {
			return nil, err
		}
	}
	return res, nil
}

func (r *PostgresLegacyCabinetItemRepository) FindDetailsByUserID(ctx context.Context, userID uuid.UUID) ([]entity.CabinetItemWithMedicineEntity, error) {
	var ents []entity.CabinetItemWithMedicineEntity
	query := queries.CabinetItem.SelectByUserIDWithName

	err := r.db.SelectContext(ctx, &ents, query, userID)
	if err != nil {
		return nil, appErrors.ErrInternal.WithError(err)
	}

	return ents, nil
}

func (r *PostgresLegacyCabinetItemRepository) FindExistingCabinetItem(ctx context.Context, userID uuid.UUID, medID uuid.UUID, date time.Time) (*cabinet_item.CabinetItem, error) {
	var ent entity.CabinetItemEntity
	query := queries.CabinetItem.SelectExistingByKey

	err := r.db.GetContext(ctx, &ent, query, userID, medID, date)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, nil
		}
		return nil, appErrors.ErrInternal.WithError(err)
	}

	return cabinet_item.NewCabinetItem(ent.ID, ent.UserID, ent.MedicineID, ent.DateOfManufacture, ent.Quantity)
}

func (r *PostgresLegacyCabinetItemRepository) FindById(ctx context.Context, id uuid.UUID) (*cabinet_item.CabinetItem, error) {
	var ent entity.CabinetItemEntity
	query := queries.CabinetItem.SelectByID

	err := r.db.GetContext(ctx, &ent, query, id)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, nil
		}
		return nil, appErrors.ErrInternal.WithError(err)
	}

	return cabinet_item.NewCabinetItem(ent.ID, ent.UserID, ent.MedicineID, ent.DateOfManufacture, ent.Quantity)
}

func (r *PostgresLegacyCabinetItemRepository) Update(ctx context.Context, item *cabinet_item.CabinetItem) error {
	ent := entity.CabinetItemEntity{
		ID:       item.ID,
		Quantity: item.Quantity,
	}

	query := queries.CabinetItem.UpdateQuantity

	_, err := r.db.NamedExecContext(ctx, query, ent)
	if err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	return nil
}

func (r *PostgresLegacyCabinetItemRepository) Save(ctx context.Context, item *cabinet_item.CabinetItem) error {
	tx, err := r.db.BeginTxx(ctx, nil)
	if err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	defer tx.Rollback()

	var cabinetID uuid.UUID
	if err := tx.GetContext(ctx, &cabinetID, queries.Cabinet.EnsureHome, uuid.New(), item.UserID); err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	if _, err := tx.ExecContext(ctx, queries.CabinetItem.InsertItem, item.ID, item.UserID, cabinetID,
		item.MedicineID, item.DateOfManufacture, item.Quantity); err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	if err := tx.Commit(); err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	return nil
}

func (r *PostgresLegacyCabinetItemRepository) Delete(ctx context.Context, id uuid.UUID) error {
	query := queries.CabinetItem.DeleteByID
	_, err := r.db.ExecContext(ctx, query, id)
	if err != nil {
		return appErrors.ErrInternal.WithError(err)
	}
	return nil
}
