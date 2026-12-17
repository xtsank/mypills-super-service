package repository

import (
	"context"
	"strings"

	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	pgDB "github.com/xtsank/mypills-super-service/src/internal/infra/postgres/db"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/entity"
	"github.com/xtsank/mypills-super-service/src/internal/infra/postgres/queries"
)

func NewPostgresMedicineCatalogRepository(i do.Injector) (medicine.ICatalogRepository, error) {
	return &PostgresMedicineRepository{db: do.MustInvoke[*pgDB.ObservedDB](i)}, nil
}

func (r *PostgresMedicineRepository) List(ctx context.Context, id *uuid.UUID, name string, limit, offset int) (medicine.Page, error) {
	page := medicine.Page{Items: []*medicine.Medicine{}, Limit: limit, Offset: offset}
	name = strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`).Replace(name)
	var idFilter any
	if id != nil {
		idFilter = *id
	}
	if err := r.db.GetContext(ctx, &page.Total, queries.Medicine.Count, idFilter, name); err != nil {
		return page, apperrors.ErrInternal.WithError(err)
	}
	var bases []entity.MedicineEntity
	if err := r.db.SelectContext(ctx, &bases, queries.Medicine.List, idFilter, name, limit, offset); err != nil {
		return page, apperrors.ErrInternal.WithError(err)
	}
	items, err := r.hydrateMedicines(ctx, bases)
	if err != nil {
		return page, err
	}
	page.Items = items
	return page, nil
}
