//go:build lab6_cabinets

package main

import "os"

func main() {
	if err := os.Setenv("SERVICE_ROLE", "cabinets"); err != nil {
		panic(err)
	}
	app := NewApp()
	if err := app.Run(); err != nil {
		app.Logger().Error("Server stopped with error", "error", err)
		os.Exit(1)
	}
}
