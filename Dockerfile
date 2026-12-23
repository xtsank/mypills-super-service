FROM golang:1.26.2-alpine AS builder
WORKDIR /app

COPY go.mod go.sum ./
RUN go mod download

COPY . .

RUN CGO_ENABLED=0 GOOS=linux go build -o /mypills-app ./src/cmd/app/main.go ./src/cmd/app/app.go
RUN for role in users catalog cabinets; do CGO_ENABLED=0 GOOS=linux go build -o /mypills-$role ./src/cmd/app/main_$role.go ./src/cmd/app/app.go || exit 1; done

FROM alpine:latest
RUN apk add --no-cache ca-certificates
WORKDIR /root/

COPY --from=builder /mypills-app .
COPY --from=builder /mypills-users /mypills-catalog /mypills-cabinets ./

COPY docs/ ./docs/

CMD ["./mypills-app"]
