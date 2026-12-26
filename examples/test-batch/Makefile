SERVICE_TITLE=Batch service to test various platform aspects
SERVICE_NAME=test-batch
VERSION := "$(shell git describe --abbrev=0 --tags 2>/dev/null)|$(shell git rev-parse --short HEAD)|$(shell date -Iseconds)"

IVCAP_SERVICE_FILE=service.json

PROJECT_DIR:=$(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
PORT=8095
SERVICE_URL=http://localhost:8099
HTTP_PROXY=http://localhost:9999
TIMEOUT=3

#include Makefile.common

# fix service ID
SERVICE_ID=urn:ivcap:service:3678e5f1-8fb7-5ad6-b65b-8bd8c23c0948

TEST_FILE=tests/req_1.json
JOB_TEMPLATE=${PROJECT_DIR}/tests/job.template.json

# wrap the bare request in TEST_FILE into a job envelope (by replacing the #REQUEST# line) and pipe it to the service
run:
	sed -e '/^#REQUEST#$$/{' -e 'r ${PROJECT_DIR}/${TEST_FILE}' -e 'd' -e '}' ${JOB_TEMPLATE} \
	| env VERSION=$(VERSION) \
		PYTHONPATH="" \
		IVCAP_BASE_URL="http://ivcap.local" \
		poetry run python ${PROJECT_DIR}/batch_service.py --test-file - --without-sidecar

run-with-proxy:
	env VERSION=$(VERSION) PYTHONPATH="" \
		PYTHONPATH=${PROJECT_DIR}/../.. \
		IVCAP_BASE_URL="http://ivcap.local" \
		http_proxy=${HTTP_PROXY} \
		python ${PROJECT_DIR}/batch_service.py

REQUEST_FILE=${PROJECT_DIR}/tests/load_1.json

test-ivcap-stream:
	jq '.["in-content"]' ${REQUEST_FILE} > /tmp/test-batch-in-content.json
	poetry ivcap job-exec /tmp/test-batch-in-content.json -- --stream

IVCAP_URL=$(shell ivcap context get url)
test-ivcap:
	cat ${REQUEST_FILE} | jq '.["in-content"]' \
	| curl -X POST \
			-H "content-type: application/json" \
			-H "Authorization: Bearer $(shell ivcap context get access-token --refresh-token)" \
			-H "Timeout: ${TIMEOUT}" \
			--data @- \
			${IVCAP_URL}/1/services2/${SERVICE_ID}/jobs

service-description:
	env VERSION=$(VERSION) \
		PYTHONPATH=${PROJECT_DIR}/../.. \
		IVCAP_BASE_URL="http://ivcap.local" \
		poetry run python ${PROJECT_DIR}/batch_service.py --print-service-description

tool-description:
	env VERSION=$(VERSION) \
		PYTHONPATH=${PROJECT_DIR}/../.. \
		IVCAP_BASE_URL="http://ivcap.local" \
		python ${PROJECT_DIR}/batch_service.py --print-tool-description

install:
	pip install -r requirements.txt

docker-run: DOCKER_TAG=${DOCKER_NAME}_${TARGET_ARCH}:${DOCKER_VERSION}
docker-run: #docker-build
	docker run -it \
		-p ${PORT}:${PORT} \
		--user ${DOCKER_USER} \
		-e LITELLM_PROXY=http://192.168.68.103:4000 \
		-e IVCAP_BASE_URL="http://ivcap.local" \
		-e http_proxy=http://192.168.68.103:9999 \
		--platform=${TARGET_PLATFORM} \
		--rm \
		${DOCKER_TAG} --@${port ${PORT}

docker-debug: #docker-build
	docker run -it \
		-p 8090:8090 \
		--user ${DOCKER_USER} \
		--platform=${TARGET_PLATFORM} \
		--entrypoint bash \
		${DOCKER_TAG_LOCAL}

# Build using local ivcap_service source code instead of published version
DOCKER_TAG_LOCAL_SRC=test-batch:local-src
docker-build-local:
	@echo "Building Docker image with local ivcap_service source..."
	docker buildx build --platform=linux/amd64 --load -f Dockerfile.local -t ${DOCKER_TAG_LOCAL_SRC} \
		--build-arg VERSION=${VERSION} \
		../../

docker-run-local: docker-build-local
	docker run -it \
		-p ${PORT}:${PORT} \
		-e IVCAP_BASE_URL="http://ivcap.local" \
		-e IVCAP_SERVICE_ID="${SERVICE_ID}" \
		-v ${PROJECT_DIR}/tests:/app/tests \
		--rm \
		${DOCKER_TAG_LOCAL_SRC} --test-file /app/tests/load_1.json --without-sidecar

# Run the locally-built image with OTEL traces/logs/metrics exported to an
# OpenObserve (or generic OTLP/HTTP collector) instance listening on the
# HOST machine. Note: the ivcap_service SDK uses the OTLP/HTTP exporters
# (opentelemetry-exporter-otlp-proto-http), so we must point at the OTLP
# *HTTP* port 4318 - NOT the OTLP gRPC port 4317 (the two are separate
# listeners/protocols and are not interchangeable).
# `host.docker.internal` resolves to the host machine from inside the
# container; `--add-host` makes this work on Linux too (it's a no-op but
# harmless on Docker Desktop for macOS/Windows, where it already works).
#
# Note: OPENOBSERVE_ENABLED is NOT needed - a resolvable
# OTEL_EXPORTER_OTLP_ENDPOINT is sufficient on its own to enable telemetry
# export. OPENOBSERVE_* vars are only needed to add OpenObserve-specific
# extras (auth, stream-name routing, org/URL-derived endpoints) on top.
OTEL_PORT=4318
docker-run-local-with-otel: docker-build-local
	docker run -it \
		--add-host=host.docker.internal:host-gateway \
		-e IVCAP_BASE_URL="http://ivcap.local" \
		-e IVCAP_SERVICE_ID="${SERVICE_ID}" \
		-e OTEL_EXPORTER_OTLP_ENDPOINT="http://host.docker.internal:${OTEL_PORT}" \
		-e OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf" \
		-v ${PROJECT_DIR}/tests:/app/tests \
		--rm \
		${DOCKER_TAG_LOCAL_SRC} --test-file /app/tests/load_1.json --with-telemetry --without-sidecar

# Build the image from the current local source (see docker-build-local) and
# publish it to IVCAP under the 'latest' tag. The image version records the
# current git tag, commit, and build timestamp.
PUBLISH_LOCAL_TAG=test_batch_amd64:latest
publish-local:
	$(MAKE) VERSION='${VERSION}' docker-build-local
	docker tag ${DOCKER_TAG_LOCAL_SRC} ${PUBLISH_LOCAL_TAG}
	@echo "INFO: Publishing docker image '${PUBLISH_LOCAL_TAG}' (version ${VERSION}) to IVCAP"
	ivcap package push --force --local ${PUBLISH_LOCAL_TAG}
	@echo "INFO: Registering service '${SERVICE_ID}' using the published image"
	$(eval pushed_image:=$(shell ivcap package list ${PUBLISH_LOCAL_TAG} | tr -s ' \t' '\n' | grep -E '/${PUBLISH_LOCAL_TAG}$$' | head -n 1))
	@if [ -z "${pushed_image}" ]; then echo "ERROR: No uploaded docker image '${PUBLISH_LOCAL_TAG}' found"; exit 1; fi
	env VERSION=${VERSION} DOCKER_IMG="${pushed_image}" \
		PYTHONPATH=${PROJECT_DIR}/../.. \
		IVCAP_BASE_URL="http://ivcap.local" \
		poetry run python ${PROJECT_DIR}/batch_service.py --print-service-description \
	| sed 's|#SERVICE_ID#|${SERVICE_ID}|' \
	| ivcap aspect update --policy urn:ivcap:policy:ivcap.open.metadata ${SERVICE_ID} -f - --timeout 600

# For reference: build using published version (standard Dockerfile)
docker-build-published:
	@echo "Building Docker image with published ivcap_service..."
	docker build -f Dockerfile -t test-batch:published \
		--build-arg VERSION=${VERSION} \
		.

docker-publish-internal:
	docker buildx build -t test-batch-amd64:published \
		--platform linux/amd64 \
		--build-arg VERSION=${VERSION} \
		--build-arg BUILD_PLATFORM=linux/amd64 \
		-f Dockerfile \
		.
	docker tag test-batch-amd64:published docker-registry.it.csiro.au/science-digital/ivcap/45a06508-5c3a-4678-8e6d-e6399bf27538/test_batch_amd64:latest
	docker push docker-registry.it.csiro.au/science-digital/ivcap/45a06508-5c3a-4678-8e6d-e6399bf27538/test_batch_amd64:latest
