# valleespyr — fractured-map posters (config/posters/maps.yaml -> build/posters/<map>/)
#
#   make poster MAP=neste          every stage: leaves, fracture, vectors, relief, web
#   make poster-serve MAP=neste    the web map at http://127.0.0.1:8642/
#
# One stage at a time, with options: uv run valleespyr poster --help

MAP ?= neste

.PHONY: poster poster-serve

poster:
	uv run valleespyr poster build $(MAP)

poster-serve:
	uv run valleespyr poster serve $(MAP)
