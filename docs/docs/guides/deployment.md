# Deployment Guide

Deploy your IVCAP service to production.

## Docker Containerization

Create a `Dockerfile`:

```dockerfile
FROM python:3.11-slim

WORKDIR /app

# Install dependencies
COPY pyproject.toml poetry.lock* ./
RUN pip install poetry && \
    poetry config virtualenvs.create false && \
    poetry install --no-dev

# Copy service code
COPY my_service.py .

# Run the service
ENTRYPOINT ["python", "my_service.py"]
```

Build the image:

```bash
docker build -t my-service:latest .
```

## Environment Configuration

### Local Development

```bash
# Optional: telemetry export (a plain OTEL endpoint is enough on its own -
# OpenObserve-specific vars are only needed for auth/stream-routing extras)
export OTEL_EXPORTER_OTLP_ENDPOINT="http://localhost:5080/api/default"
export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"

# Run the service
python my_service.py --print-service-description
```

To test locally without a reachable sidecar, add `--without-sidecar`
(typically combined with `--test-file`) so events/results delivery attempts
are silently skipped instead of retrying/warning:

```bash
python my_service.py --test-file job.json --without-sidecar
```

### Running a Single Request from the Command Line

`--request-file` runs the service once on a *plain request* - just the JSON
that your input model describes, without the job envelope that `--test-file`
needs - and exits. By default it does not contact a sidecar, which makes it suitable for
scripts and workflow engines (e.g. one step of a Nextflow pipeline):

```bash
python my_service.py --request-file request.json --result-file result.json
echo '{"value": "hi"}' | python my_service.py --request-file -   # result on stdout
```

To deliver progress events and the result to a configured sidecar instead,
use `--with-sidecar` with `IVCAP_BASE_URL` set. This also overrides
`IVCAP_WITHOUT_SIDECAR`. The result is still written locally:

```bash
python my_service.py --request-file request.json --with-sidecar
```

- `--result-file PATH` writes the result there (atomically) instead of stdout.
  It also works with `--test-file`.
- `--request-file` and `--test-file` are mutually exclusive.
- The exit code reports the outcome, and on any failure the result holds an
  error document (see [Error Handling](error-handling.md#error-results)):

| Exit code | Meaning |
|-----------|---------|
| `0` | success |
| `1` | the job failed (`category: execution_failed`) |
| `2` | the request was unusable: file unreadable or not JSON, validation failed, or the worker raised `InputError` (`category: invalid_request`) |

### Production Environment

Set environment variables in your deployment:

```bash
# Service configuration (IVCAP_BASE_URL is normally injected by the
# platform runtime; set it yourself only when running outside a
# platform-managed container)
export IVCAP_BASE_URL="http://ivcap.local"
export IVCAP_SERVICE_ID="urn:ivcap:service:..."

# Observability - a plain OTEL endpoint is sufficient on its own
export OTEL_EXPORTER_OTLP_ENDPOINT="https://observe.example.com/api/production"
export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"

# Optional: only needed for auth against a secured OpenObserve instance
export OPENOBSERVE_USERNAME="service@example.com"
export OPENOBSERVE_TOKEN="<production-token>"

# Custom settings
export API_KEY="<external-api-key>"
export LOG_LEVEL="INFO"
```

## Service Registration

Get the service definition:

```bash
docker run my-service:latest --print-service-description > service.json
```

Register with IVCAP:

```bash
ivcap service register service.json
```

## Kubernetes Deployment

Create a `deployment.yaml`:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: my-service
spec:
  replicas: 3
  selector:
    matchLabels:
      app: my-service
  template:
    metadata:
      labels:
        app: my-service
    spec:
      containers:
      - name: my-service
        image: my-service:latest
        env:
        - name: OTEL_EXPORTER_OTLP_ENDPOINT
          value: "https://observe.example.com/api/production"
        - name: OTEL_EXPORTER_OTLP_PROTOCOL
          value: "http/protobuf"
        # Optional: only needed for auth against a secured OpenObserve instance
        - name: OPENOBSERVE_TOKEN
          valueFrom:
            secretKeyRef:
              name: observability
              key: token
        resources:
          requests:
            memory: "256Mi"
            cpu: "250m"
          limits:
            memory: "512Mi"
            cpu: "500m"
```

Deploy:

```bash
kubectl apply -f deployment.yaml
```

## Scalability Patterns

### Horizontal Scaling

The IVCAP platform automatically distributes jobs across service instances. Design your service to be stateless:

```python
def process_job(req: Request, ctx: JobContext) -> Result:
    # Don't store state between jobs
    # Each job runs independently
    return Result(result=process(req.data))
```

### Resource Requirements

Resource requests/limits are **not** part of the `Service(...)` constructor.
Instead, the SDK reads them from a `resources.json` file (or the file named
by `IVCAP_RESOURCES_FILE`) next to your service entry point when generating
the service definition:

```json
{
  "limits": {"cpu": "2", "memory": "4Gi"},
  "requests": {"cpu": "1", "memory": "2Gi"}
}
```

See the [Service Definition Schema](../reference/service-definition.md) and
[`IVCAP_RESOURCES_FILE`](../reference/environment-variables.md#ivcap_resources_file)
reference for details.

## Monitoring

### Health Checks

Implement health monitoring:

```bash
# Docker health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import ivcap_service; print('healthy')"
```

### Log Aggregation

Logs automatically export to OpenObserve. Query them:

```bash
# View service logs
ivcap logs -service my-service -hours 1
```

## Troubleshooting

### Container Won't Start

Check logs:

```bash
docker logs my-service
```

Ensure service code is correct:

```bash
# Test locally
docker run -it my-service:latest --print-service-description
```

### Jobs Failing

Check OpenObserve for logs and errors. Common issues:

1. Missing environment variables
2. Network connectivity to IVCAP
3. Insufficient resources
4. Unhandled exceptions

### Performance Issues

1. **Increase replicas** for more parallel processing
2. **Optimize code** to process faster
3. **Profile** using OpenObserve metrics
4. **Use caching** for expensive operations

## See Also

- [Best Practices](best-practices.md) — Production patterns
- [Observability](observability.md) — Monitoring setup
- [Error Handling](error-handling.md) — Robust error handling
