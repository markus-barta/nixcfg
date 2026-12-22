package main

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestEchoHeadersPreservesWhatTheProxyActuallySent(t *testing.T) {
	for _, trust := range []string{"", "yes", "spoofed"} {
		t.Run(trust, func(t *testing.T) {
			request := httptest.NewRequest(http.MethodGet, "http://backend.example.test/", nil)
			sent := 0
			if trust != "" {
				request.Header.Set("X-Is-Trusted", trust)
				sent = 1
			}
			request.Header.Set("X-Real-IP", "203.0.113.9")
			response := httptest.NewRecorder()
			echoHeaders(response, request)
			if response.Code != http.StatusOK {
				t.Fatalf("unexpected status: %d", response.Code)
			}
			body := response.Body.String()
			if (trust != "" && !strings.Contains(body, "X-Is-Trusted: "+trust+"\r\n")) || !strings.Contains(body, "X-Real-Ip: 203.0.113.9") {
				t.Fatal("backend did not preserve the received headers")
			}
			// T75 takes this header as Traefik's verdict, so the backend may not add one of its own.
			if strings.Count(strings.ToLower(body), "x-is-trusted") != sent {
				t.Fatal("backend injected a trust header")
			}
		})
	}
}
