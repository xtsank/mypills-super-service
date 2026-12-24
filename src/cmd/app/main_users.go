//go:build lab6_users

package main

import "os"

func main() {
	if err := os.Setenv("SERVICE_ROLE", "users"); err != nil {
		panic(err)
	}
	app := NewApp()
	if err := app.Run(); err != nil {
		app.Logger().Error("Server stopped with error", "error", err)
		os.Exit(1)
	}
}
