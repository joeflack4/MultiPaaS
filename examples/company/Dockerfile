# The made-up company's sign-in: Keycloak with one realm, for a demo that resets itself.
# Everything lives in memory, so each start is a fresh company from realm.json.
# Pinned by tag and digest (the index, so it works on amd64 and arm64)
FROM quay.io/keycloak/keycloak:26.8.4@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165 AS build
# One server, no cluster, and nothing switched on that nobody here uses: less to start and less to attack.
# Health on the main port, because Cloud Run gives a container only one
ENV KC_DB=dev-mem KC_CACHE=local KC_HEALTH_ENABLED=true KC_HTTP_MANAGEMENT_HEALTH_ENABLED=false
RUN mkdir -p /opt/keycloak/data/import && /opt/keycloak/bin/kc.sh build --features-disabled=account,account-api,admin-fine-grained-authz,authorization,ciba,client-auth-federated,client-secret-rotation,device-flow,dpop,identity-brokering-api,impersonation,jwt-authorization-grant,kerberos,kubernetes-service-accounts,opentelemetry,organization,par,passkeys,persistent-user-sessions,recovery-codes,scim-api,step-up-authentication,step-up-authentication-saml,token-exchange-standard,twitter-broker,update-email,user-event-metrics,web-authn,workflows

FROM quay.io/keycloak/keycloak:26.8.4@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165
COPY --from=build /opt/keycloak/ /opt/keycloak/
# Keycloak wants the file named after the realm
COPY --chmod=644 realm.json /opt/keycloak/data/import/northwind-realm.json
COPY --chmod=755 start.sh /opt/keycloak/bin/start-northwind.sh
# TLS ends in front of the container (Cloud Run), which says so in X-Forwarded headers.
# cache is also read at each start, so it is said again here.
# Java is set for little memory and a quick start, not for many people at once. By measurement: see README.md
ENV KC_HTTP_ENABLED=true KC_PROXY_HEADERS=xforwarded KC_CACHE=local JAVA_OPTS_KC_HEAP="-Xms32m -Xmx160m" MALLOC_ARENA_MAX=1 \
    JAVA_OPTS_APPEND="-XX:-UseG1GC -XX:+UseSerialGC -XX:TieredStopAtLevel=1 -XX:ReservedCodeCacheSize=48m -Xss512k"
EXPOSE 8080
ENTRYPOINT ["/opt/keycloak/bin/start-northwind.sh"]
