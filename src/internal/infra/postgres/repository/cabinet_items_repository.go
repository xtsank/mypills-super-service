package repository

import (
	"context"
	"database/sql"
	"errors"
	"fmt"

	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	"github.com/xtsank/mypills-super-service/src/internal/domain/cabinet"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	pgDB "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/entity"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
)

type PostgresCabinetItemRepository struct {
	db          *pgDB.ObservedDB
	distributed bool
}

func NewPostgresCabinetItemRepository(i do.Injector) (cabinet.ICabinetItemRepository, error) {
	return &PostgresCabinetItemRepository{db: do.MustInvoke[*pgDB.ObservedDB](i), distributed: do.MustInvoke[*config.Config](i).ServiceRole == "cabinets"}, nil
}

func mapCabinetItemEntity(e entity.CabinetItemDetailsEntity) cabinet.Item {
	item := cabinet.Item{
		ID:                e.ID,
		UserID:            e.UserID,
		CabinetID:         e.CabinetID,
		MedicineID:        e.MedicineID,
		MedicineName:      e.MedicineName,
		UnitID:            e.UnitID,
		ExpireMonths:      e.ExpireMonths,
		DateOfManufacture: e.DateOfManufacture,
		Quantity:          e.Quantity,
		MinimumQuantity:   e.MinimumQuantity,
	}
	if e.ExpiresAt != nil {
		item.ExpiresAt = *e.ExpiresAt
	}
	return item
}

func (r *PostgresCabinetItemRepository) List(ctx context.Context, userID, cabinetID uuid.UUID) ([]cabinet.Item, error) {
	var entities []entity.CabinetItemDetailsEntity
	query := queries.CabinetItems.List
	if r.distributed {
		query = `SELECT id,user_id,cabinet_id,medicine_id,medicine_name,expire_months,unit_id,expires_at,date_of_manufacture,quantity,minimum_quantity FROM user_medicine WHERE user_id=$1 AND cabinet_id=$2`
	}
	if err := r.db.SelectContext(ctx, &entities, query, userID, cabinetID); err != nil {
		return nil, apperrors.ErrInternal.WithError(err)
	}
	items := make([]cabinet.Item, 0, len(entities))
	for _, entity := range entities {
		items = append(items, mapCabinetItemEntity(entity))
	}

	return items, nil
}

func (r *PostgresCabinetItemRepository) Find(ctx context.Context, userID, cabinetID, id uuid.UUID) (*cabinet.Item, error) {
	var result entity.CabinetItemDetailsEntity
	query := queries.CabinetItems.Find
	if r.distributed {
		query = `SELECT id,user_id,cabinet_id,medicine_id,medicine_name,expire_months,unit_id,expires_at,date_of_manufacture,quantity,minimum_quantity FROM user_medicine WHERE user_id=$1 AND cabinet_id=$2 AND id=$3`
	}
	err := r.db.GetContext(ctx, &result, query, userID, cabinetID, id)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, apperrors.ErrInternal.WithError(err)
	}
	item := mapCabinetItemEntity(result)

	return &item, nil
}

func (r *PostgresCabinetItemRepository) Create(ctx context.Context, item cabinet.Item) error {
	tx, err := r.db.BeginTxx(ctx, nil)
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	defer tx.Rollback()
	key := fmt.Sprintf("%s:%s:%s", item.CabinetID, item.MedicineID, item.DateOfManufacture.Format("2006-01-02"))
	if _, err := tx.ExecContext(ctx, queries.CabinetItems.LockDuplicate, key); err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	var exists bool
	if err := tx.GetContext(ctx, &exists, queries.CabinetItems.ExistsDuplicate,
		item.CabinetID, item.MedicineID, item.DateOfManufacture); err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	if exists {
		return apperrors.ErrCabinetItemConflict.WithSource()
	}
	query := queries.CabinetItems.Create
	args := []any{item.ID, item.UserID, item.CabinetID, item.MedicineID, item.DateOfManufacture, item.Quantity, item.MinimumQuantity}
	if r.distributed {
		query = `INSERT INTO user_medicine(id,user_id,cabinet_id,medicine_id,date_of_manufacture,quantity,minimum_quantity,medicine_name,expire_months,unit_id,expires_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`
		args = append(args, item.MedicineName, item.ExpireMonths, item.UnitID, item.ExpiryDate())
	}
	_, err = tx.ExecContext(ctx, query, args...)
	if err != nil {
		return mapCabinetDBError(err)
	}
	if err := tx.Commit(); err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	return nil
}

func (r *PostgresCabinetItemRepository) Update(ctx context.Context, item cabinet.Item) error {
	query := queries.CabinetItems.Update
	args := []any{item.ID, item.UserID, item.CabinetID, item.Quantity, item.MinimumQuantity, item.DateOfManufacture, item.MedicineID}
	if r.distributed {
		query = `UPDATE user_medicine SET quantity=$4,minimum_quantity=$5,date_of_manufacture=$6,expires_at=$8 WHERE id=$1 AND user_id=$2 AND cabinet_id=$3 AND NOT EXISTS (SELECT 1 FROM user_medicine other WHERE other.cabinet_id=$3 AND other.medicine_id=$7 AND other.date_of_manufacture=$6 AND other.id<>$1)`
		args = append(args, item.ExpiryDate())
	}
	result, err := r.db.ExecContext(ctx, query, args...)
	if err != nil {
		return mapCabinetDBError(err)
	}
	count, err := result.RowsAffected()
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	if count == 0 {
		return apperrors.ErrCabinetItemConflict.WithSource()
	}
	return nil
}

func (r *PostgresCabinetItemRepository) Delete(ctx context.Context, userID, cabinetID, id uuid.UUID) error {
	result, err := r.db.ExecContext(ctx, queries.CabinetItems.Delete, id, userID, cabinetID)
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	count, err := result.RowsAffected()
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	if count == 0 {
		return apperrors.ErrCabinetItemNotFound.WithSource()
	}
	return nil
}
