# Integration environment gateway values (SSM-templated)
#
# CDK IngressStack creates EIPs and ACM cert, stores in SSM.
# CI reads SSM at deploy time and substitutes via envsubst.
#
# EIP_ALLOCATIONS and ACM_CERTIFICATE_ARN are their own SSM parameters,
# published only when they exist:
#   /fangorn/integ/gateway/eip-allocations     → EIP_ALLOCATIONS
#   /fangorn/integ/gateway/acm-certificate-arn → ACM_CERTIFICATE_ARN

gateway:
  hostname: fangorn-integ.example.com
  # Declared so a helm upgrade run outside the deploy script keeps the 443
  # listener; the load balancer terminates TLS, matching the edge contract the
  # deploy script's --set applies.
  tlsTermination: nlb

dns:
  enabled: true

mlops:
  enabled: true

observability:
  enabled: true

roots:
  esri:
    servers:
      - name: roots-geospatial-esri-1
        routePath: esri-1
      - name: roots-geospatial-esri-2
        routePath: esri-2
  ogc:
    servers:
      - name: roots-geospatial-ogc-usgs
        routePath: ogc-usgs
      - name: roots-geospatial-ogc-noaa
        routePath: ogc-noaa
  stac:
    servers:
      - name: roots-geospatial-stac
        routePath: stac
        port: 8000
  openapi:
    servers:
      - name: roots-connectors-openapi
        routePath: openapi
        port: 8000

envoyService:
  type: LoadBalancer
  annotations:
    service.beta.kubernetes.io/aws-load-balancer-type: external
    service.beta.kubernetes.io/aws-load-balancer-nlb-target-type: ip
    service.beta.kubernetes.io/aws-load-balancer-scheme: internet-facing
    service.beta.kubernetes.io/aws-load-balancer-healthcheck-protocol: HTTP
    service.beta.kubernetes.io/aws-load-balancer-healthcheck-path: /healthz
    service.beta.kubernetes.io/aws-load-balancer-healthcheck-port: "3000"
    service.beta.kubernetes.io/aws-load-balancer-healthcheck-interval: "10"
    service.beta.kubernetes.io/aws-load-balancer-cross-zone-load-balancing-enabled: "true"
    service.beta.kubernetes.io/aws-load-balancer-eip-allocations: "${EIP_ALLOCATIONS}"
    service.beta.kubernetes.io/aws-load-balancer-ssl-cert: "${ACM_CERTIFICATE_ARN}"
    service.beta.kubernetes.io/aws-load-balancer-ssl-ports: "443"
    # Pinned here too so a values-only helm upgrade or rollback can't revert the NLB to the default TLS policy.
    service.beta.kubernetes.io/aws-load-balancer-ssl-negotiation-policy: ELBSecurityPolicy-TLS13-1-2-2021-06
    service.beta.kubernetes.io/aws-load-balancer-target-group-attributes: stickiness.enabled=false
