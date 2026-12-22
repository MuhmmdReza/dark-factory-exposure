# Run Instructions for Stage 1

## Build Container
```bash
docker build -t exposure-service-stage-1 .
```

## Run Container
```bash
docker run -d -p 8080:8080 -v exposure_data:/app/data --name exposure-service exposure-service-stage-1
```

## Check Health
```bash
curl http://localhost:8080/health
```
