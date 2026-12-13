# valleespyr — fractured-map posters (config/posters/maps.yaml -> build/posters/<map>/)
#
#   make poster MAP=neste          every stage: leaves, fracture, vectors, relief, web
#   make serve                     every built web map, as the published site, at http://127.0.0.1:8642/
#   make publish                   the web maps of MAPS into docs/ (GitHub Pages), with an index
#
# One stage at a time, with options: uv run valleespyr poster --help

MAP ?= neste
MAPS ?= neste tarbes_andorre

.PHONY: poster serve publish

poster:
	uv run valleespyr poster build $(MAP)

serve:
	uv run valleespyr poster serve

publish:
	uv run valleespyr poster publish $(MAPS)
