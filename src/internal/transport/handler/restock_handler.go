package handler

import (
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/domain/restock"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/pharmacy"
	"github.com/xtsank/mypills-super-service/src/internal/service"
	"github.com/xtsank/mypills-super-service/src/internal/service/command"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/req"
	"github.com/xtsank/mypills-super-service/src/internal/transport/middleware"
)

type RestockHandler struct {
	restockService service.IRestockService
}

func NewRestockHandler(i do.Injector) (*RestockHandler, error) {
	restockService := do.MustInvoke[service.IRestockService](i)
	return &RestockHandler{restockService: restockService}, nil
}

func (h *RestockHandler) RegisterRoutes(rg *gin.RouterGroup) {
	restock := rg.Group("/restock-list")
	{
		restock.GET("", h.List)
		restock.GET("/price", h.Price)
		restock.POST("", h.Create)
		restock.PATCH("/:id", h.Update)
		restock.DELETE("/:id", h.Delete)
	}
}

func (h *RestockHandler) List(c *gin.Context) {
	userID, ok := requestUserID(c)
	if !ok {
		return
	}
	input, ok := pageRequest(c)
	if !ok {
		return
	}
	cmd := command.NewListRestockCmd(userID, input.ID, input.Limit, input.Offset)
	page, err := h.restockService.List(c.Request.Context(), cmd)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Set(middleware.ResponsePayloadKey, page)
	c.Set(middleware.ResponseStatusKey, http.StatusOK)
}

func (h *RestockHandler) Create(c *gin.Context) {
	userID, ok := requestUserID(c)
	if !ok {
		return
	}
	var input req.RestockItemCreateDto
	if !bindBody(c, &input) {
		return
	}
	cmd := command.NewCreateRestockCmd(userID, input.MedicineID, input.DesiredQuantity)
	item, err := h.restockService.Create(c.Request.Context(), cmd)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Header("Location", "/api/v2/restock-list?id="+item.ID.String())
	c.Set(middleware.ResponsePayloadKey, item)
	c.Set(middleware.ResponseStatusKey, http.StatusCreated)
}

func (h *RestockHandler) Update(c *gin.Context) {
	userID, ok := requestUserID(c)
	if !ok {
		return
	}
	path, ok := pathIDRequest(c, "id")
	if !ok {
		return
	}
	var input req.RestockItemPatchDto
	if !bindBody(c, &input) {
		return
	}
	cmd := command.NewUpdateRestockCmd(userID, path.ID, input.DesiredQuantity)
	item, err := h.restockService.Update(c.Request.Context(), cmd)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Set(middleware.ResponsePayloadKey, item)
	c.Set(middleware.ResponseStatusKey, http.StatusOK)
}

func (h *RestockHandler) Delete(c *gin.Context) {
	userID, ok := requestUserID(c)
	if !ok {
		return
	}
	path, ok := pathIDRequest(c, "id")
	if !ok {
		return
	}
	cmd := command.NewDeleteRestockCmd(userID, path.ID)
	if err := h.restockService.Delete(c.Request.Context(), cmd); err != nil {
		_ = c.Error(err)
		return
	}
	c.Status(http.StatusNoContent)
}

// Price calculates the cost of the authenticated user's entire restock list.
func (h *RestockHandler) Price(c *gin.Context) {
	userID, ok := requestUserID(c)
	if !ok {
		return
	}
	client, err := pharmacy.FromEnv()
	if err != nil {
		_ = c.Error(pharmacy.ErrUnavailable.WithError(err))
		return
	}
	const limit = 100
	items := []restock.Item{}
	for offset := 0; ; offset += limit {
		page, err := h.restockService.List(c.Request.Context(), command.NewListRestockCmd(userID, nil, limit, offset))
		if err != nil {
			_ = c.Error(err)
			return
		}
		for _, item := range page.Items {
			items = append(items, restock.Item{MedicineID: item.MedicineID, MedicineName: item.MedicineName, DesiredQuantity: item.DesiredQuantity})
		}
		if offset+len(page.Items) >= page.Total {
			break
		}
		if len(page.Items) == 0 {
			_ = c.Error(apperrors.ErrInternal.WithSource())
			return
		}
	}
	result, err := client.Price(c.Request.Context(), items)
	if err != nil {
		_ = c.Error(err)
		return
	}
	c.Set(middleware.ResponsePayloadKey, result)
	c.Set(middleware.ResponseStatusKey, http.StatusOK)
}
