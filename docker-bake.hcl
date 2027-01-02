# The image of demo/compose.yaml, for the processor of this computer, from the package in dist/:
#
#   uv run --no-sync iglootools repo python build
#   docker buildx bake
#   docker compose -f demo/compose.yaml run --rm demo
#
# It takes the name of the published image, for Compose to run it. To go back to that one:
# docker compose -f demo/compose.yaml pull

group "default" {
  targets = ["demo"]
}

target "demo" {
  context    = "."
  dockerfile = "demo/image/Dockerfile"
  # What its FROM names.
  contexts = { storage-host = "target:storage-host" }
  tags     = ["ghcr.io/iglootools/nbkp-demo:latest"]
  # Into Docker's own images, whichever builder is in use.
  output = ["type=docker"]
}

# The storage host of `nbkp demo seed`, which builds it by itself.
target "storage-host" {
  context = "nbkp/remote/testkit/dockerbuild"
}
