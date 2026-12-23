package repository

import (
	"context"
	"database/sql"
	"errors"

	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	"github.com/xtsank/mypills-super-service/src/internal/domain/restock"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	pgDB "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/entity"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
)

type PostgresRestockRepository struct {
	db          *pgDB.ObservedDB
	distributed bool
}

func NewPostgresRestockRepository(i do.Injector) (restock.IRestockRepository, error) {
	return &PostgresRestockRepository{db: do.MustInvoke[*pgDB.ObservedDB](i), distributed: do.MustInvoke[*config.Config](i).ServiceRole == "cabinets"}, nil
}

func mapRestockEntity(e entity.RestockEntity) restock.Item {
	return restock.Item{ID: e.ID, UserID: e.UserID, MedicineID: e.MedicineID,
		MedicineName: e.MedicineName, DesiredQuantity: e.DesiredQuantity}
}

func (r *PostgresRestockRepository) List(ctx context.Context, userID uuid.UUID, id *uuid.UUID, limit, offset int) (restock.Page, error) {
	p := restock.Page{Items: []restock.Item{}, Limit: limit, Offset: offset}
	var idFilter any
	if id != nil {
		idFilter = *id
	}
	countQuery, listQuery := queries.Restock.Count, queries.Restock.List
	if r.distributed {
		countQuery = `SELECT count(*) FROM restock_items WHERE user_id=$1 AND ($2::uuid IS NULL OR id=$2)`
		listQuery = `SELECT id,user_id,medicine_id,medicine_name,desired_quantity FROM restock_items WHERE user_id=$1 AND ($2::uuid IS NULL OR id=$2) ORDER BY id LIMIT $3 OFFSET $4`
	}
	if err := r.db.GetContext(ctx, &p.Total, countQuery, userID, idFilter); err != nil {
		return p, apperrors.ErrInternal.WithError(err)
	}
	var entities []entity.RestockEntity
	if err := r.db.SelectContext(ctx, &entities, listQuery, userID, idFilter, limit, offset); err != nil {
		return p, apperrors.ErrInternal.WithError(err)
	}
	for _, e := range entities {
		p.Items = append(p.Items, mapRestockEntity(e))
	}

	return p, nil
}

func (r *PostgresRestockRepository) Find(ctx context.Context, userID, id uuid.UUID) (*restock.Item, error) {
	var e entity.RestockEntity
	query := queries.Restock.Find
	if r.distributed {
		query = `SELECT id,user_id,medicine_id,medicine_name,desired_quantity FROM restock_items WHERE user_id=$1 AND id=$2`
	}
	err := r.db.GetContext(ctx, &e, query, userID, id)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, apperrors.ErrInternal.WithError(err)
	}
	item := mapRestockEntity(e)

	return &item, nil
}

func (r *PostgresRestockRepository) Create(ctx context.Context, item restock.Item) error {
	query := queries.Restock.Create
	args := []any{item.ID, item.UserID, item.MedicineID, item.DesiredQuantity}
	if r.distributed {
		query = `INSERT INTO restock_items(id,user_id,medicine_id,desired_quantity,medicine_name) VALUES ($1,$2,$3,$4,$5)`
		args = append(args, item.MedicineName)
	}
	_, err := r.db.ExecContext(ctx, query, args...)
	if err != nil {
		var pgErr interface{ SQLState() string }
		if errors.As(err, &pgErr) && pgErr.SQLState() == "23505" {
			return apperrors.ErrRestockItemConflict.WithError(err)
		}
		return apperrors.ErrInternal.WithError(err)
	}
	return nil
}

func (r *PostgresRestockRepository) Update(ctx context.Context, item restock.Item) error {
	result, err := r.db.ExecContext(ctx, queries.Restock.Update,
		item.ID, item.UserID, item.DesiredQuantity)
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	count, err := result.RowsAffected()
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	if count == 0 {
		return apperrors.ErrRestockItemNotFound.WithSource()
	}
	return nil
}

func (r *PostgresRestockRepository) Delete(ctx context.Context, userID, id uuid.UUID) error {
	result, err := r.db.ExecContext(ctx, queries.Restock.Delete, id, userID)
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	count, err := result.RowsAffected()
	if err != nil {
		return apperrors.ErrInternal.WithError(err)
	}
	if count == 0 {
		return apperrors.ErrRestockItemNotFound.WithSource()
	}
	return nil
}
