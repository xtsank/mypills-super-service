package service

import (
	"context"
	"go.opentelemetry.io/otel"
	"os"
	"sort"
	"time"

	"github.com/google/uuid"
	"github.com/samber/do/v2"
	"github.com/xtsank/mypills-super-service/src/internal/config"
	"github.com/xtsank/mypills-super-service/src/internal/domain/cabinet"
	"github.com/xtsank/mypills-super-service/src/internal/domain/dictionary"
	"github.com/xtsank/mypills-super-service/src/internal/domain/medicine"
	"github.com/xtsank/mypills-super-service/src/internal/domain/user"
	apperrors "github.com/xtsank/mypills-super-service/src/internal/errors"
	"github.com/xtsank/mypills-super-service/src/internal/interservice"
	"github.com/xtsank/mypills-super-service/src/internal/service/command"
	"github.com/xtsank/mypills-super-service/src/internal/transport/dto/res"
)

type IRecommendationService interface {
	List(ctx context.Context, cmd *command.ListRecommendationsCmd) (*res.RecommendationResultDto, error)
}

type RecommendationService struct {
	users      recommendationUserReader
	medicines  recommendationMedicineReader
	cabinets   cabinet.ICabinetRepository
	items      cabinet.ICabinetItemRepository
	dictionary recommendationUnitsReader
}

type recommendationUserReader interface {
	FindByID(context.Context, uuid.UUID) (*user.User, error)
}
type recommendationMedicineReader interface {
	FindByIllness(context.Context, uuid.UUID) ([]*medicine.Medicine, error)
}
type recommendationUnitsReader interface {
	ListUnits(context.Context) ([]dictionary.Item, error)
}

func NewRecommendationService(i do.Injector) (IRecommendationService, error) {
	if do.MustInvoke[*config.Config](i).ServiceRole == "cabinets" {
		token := os.Getenv("INTERNAL_SERVICE_TOKEN")
		users := interservice.ReadClient{BaseURL: os.Getenv("USERS_SERVICE_URL"), Token: token}
		catalog := interservice.ReadClient{BaseURL: os.Getenv("CATALOG_SERVICE_URL"), Token: token}
		return &RecommendationService{
			users: remoteRecommendationUsers{users}, medicines: remoteRecommendationCatalog{catalog},
			dictionary: remoteRecommendationCatalog{catalog},
			cabinets:   do.MustInvoke[cabinet.ICabinetRepository](i),
			items:      do.MustInvoke[cabinet.ICabinetItemRepository](i),
		}, nil
	}
	return &RecommendationService{
		users:      do.MustInvoke[user.IUserRepository](i),
		medicines:  do.MustInvoke[medicine.IMedicineRepository](i),
		cabinets:   do.MustInvoke[cabinet.ICabinetRepository](i),
		items:      do.MustInvoke[cabinet.ICabinetItemRepository](i),
		dictionary: do.MustInvoke[dictionary.IRepository](i),
	}, nil
}

func (s *RecommendationService) List(ctx context.Context, cmd *command.ListRecommendationsCmd) (*res.RecommendationResultDto, error) {
	ctx, span := otel.Tracer("mypills/service").Start(ctx, "service.RecommendationService.List")
	defer span.End()
	result := make([]medicine.Recommendation, 0)
	profile, err := s.users.FindByID(ctx, cmd.UserID)
	if err != nil {
		return nil, err
	}
	if profile == nil {
		return nil, apperrors.ErrUserNotFound.WithSource()
	}
	if err := s.checkRecommendationCabinet(ctx, cmd); err != nil {
		return nil, err
	}

	medicines, err := s.medicines.FindByIllness(ctx, cmd.IllnessID)
	if err != nil {
		return nil, err
	}
	_, filterSpan := otel.Tracer("mypills/service").Start(ctx, "service.recommendation.filter_medicines")
	safe := make(map[uuid.UUID]*medicine.Medicine, len(medicines))
	for _, item := range medicines {
		if item.IsSafeFor(profile) {
			safe[item.ID] = item
		}
	}
	filterSpan.End()
	units, err := s.dictionary.ListUnits(ctx)
	if err != nil {
		return nil, err
	}
	unitNames := make(map[uuid.UUID]string, len(units))
	for _, item := range units {
		unitNames[item.ID] = item.Name
	}
	now := time.Now()
	today := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, now.Location())
	todayKey := today.Format("2006-01-02")
	result, err = s.collectRecommendations(ctx, cmd, profile, safe, unitNames, todayKey)
	if err != nil {
		return nil, err
	}
	_, sortSpan := otel.Tracer("mypills/service").Start(ctx, "service.recommendation.sort")
	sortRecommendations(result)
	sortSpan.End()
	return res.NewRecommendationResultDto(result), nil
}

func (s *RecommendationService) collectRecommendations(ctx context.Context, cmd *command.ListRecommendationsCmd, profile *user.User, safe map[uuid.UUID]*medicine.Medicine, unitNames map[uuid.UUID]string, todayKey string) ([]medicine.Recommendation, error) {
	ctx, span := otel.Tracer("mypills/service").Start(ctx, "service.RecommendationService.collectRecommendations")
	defer span.End()
	result := make([]medicine.Recommendation, 0)
	for offset := 0; ; offset += 100 {
		page, err := s.cabinets.List(ctx, cmd.UserID, cmd.CabinetID, 100, offset)
		if err != nil {
			return nil, err
		}
		for _, group := range page.Items {
			stock, err := s.items.List(ctx, cmd.UserID, group.ID)
			if err != nil {
				return nil, err
			}
			result = appendRecommendations(result, stock, group.ID, profile, safe, unitNames, todayKey)
		}
		if offset+len(page.Items) >= page.Total {
			break
		}
	}
	return result, nil
}

func appendRecommendations(result []medicine.Recommendation, stock []cabinet.Item, groupID uuid.UUID, profile *user.User, safe map[uuid.UUID]*medicine.Medicine, unitNames map[uuid.UUID]string, todayKey string) []medicine.Recommendation {
	for _, item := range stock {
		med := safe[item.MedicineID]
		if med == nil || item.Quantity <= 0 || item.ExpiryDate().Format("2006-01-02") < todayKey {
			continue
		}
		dosage, frequency := med.CalculateDosage(profile)
		if dosage <= 0 || frequency <= 0 || item.Quantity < float64(dosage) {
			continue
		}
		result = append(result, medicine.Recommendation{
			MedicineID: med.ID, CabinetID: groupID, CabinetItemID: item.ID,
			Name: med.Name, MethodOfApplication: med.MethodOfApplication,
			Dosage: dosage, UnitName: unitNames[med.Unit], FrequencyPerDay: frequency,
			QuantityInCabinet: item.Quantity,
		})
	}
	return result
}

func (s *RecommendationService) checkRecommendationCabinet(ctx context.Context, cmd *command.ListRecommendationsCmd) error {
	ctx, span := otel.Tracer("mypills/service").Start(ctx, "service.RecommendationService.checkRecommendationCabinet")
	defer span.End()
	if cmd.CabinetID != nil {
		owned, err := s.cabinets.Find(ctx, cmd.UserID, *cmd.CabinetID)
		if err != nil {
			return err
		}
		if owned == nil {
			return apperrors.ErrCabinetNotFound.WithSource()
		}
	}
	return nil
}

func sortRecommendations(result []medicine.Recommendation) {
	sort.Slice(result, func(i, j int) bool {
		a, b := result[i], result[j]
		if a.Name != b.Name {
			return a.Name < b.Name
		}
		if a.MedicineID != b.MedicineID {
			return a.MedicineID.String() < b.MedicineID.String()
		}
		return a.CabinetItemID.String() < b.CabinetItemID.String()
	})
}
