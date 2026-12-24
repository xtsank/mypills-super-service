//go:build lab5

package e2e_test

import (
	"testing"

	"github.com/cucumber/godog"
	"github.com/stretchr/testify/require"
)

// Validate the packaged Gherkin files before starting the mail-enabled stand.
func TestBDD_AuthenticationFeaturesAreEmbedded(t *testing.T) {
	for _, tag := range []string{"@two_factor", "@lockout", "@recovery", "@rotation"} {
		t.Run(tag, func(t *testing.T) {
			suite := godog.TestSuite{Options: &godog.Options{
				FS: authFeatures, Paths: []string{"features"}, Tags: tag,
			}}
			features, err := suite.RetrieveFeatures()
			require.NoError(t, err, "Gherkin files must be embedded with //go:embed")
			count := 0
			for _, feature := range features {
				count += len(feature.Pickles)
			}
			require.Equal(t, 1, count, "Each authentication tag must select one scenario")
		})
	}
}
