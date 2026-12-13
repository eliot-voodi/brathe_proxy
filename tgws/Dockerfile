FROM golang:1.23-alpine AS build
WORKDIR /src
COPY go.mod ./
COPY *.go ./
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="-s -w" -o /out/tgws .

FROM alpine:3.20
RUN apk add --no-cache ca-certificates \
  && adduser -D -H -u 65532 tgws
COPY --from=build /out/tgws /usr/local/bin/tgws
USER tgws
EXPOSE 1080
ENTRYPOINT ["/usr/local/bin/tgws"]
