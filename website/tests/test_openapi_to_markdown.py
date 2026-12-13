from __future__ import annotations

from typing import Any

from openapi_to_markdown import render

SCHEMA: dict[str, Any] = {
    "info": {"title": "Cerebrum", "version": "0.1.0"},
    "paths": {
        "/api/search": {
            "get": {
                "summary": "Search",
                "parameters": [
                    {
                        "name": "q",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "string", "default": ""},
                    }
                ],
                "responses": {
                    "200": {
                        "description": "Successful Response",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/NoteMeta"},
                                }
                            }
                        },
                    }
                },
            }
        },
        "/api/notes/{path}": {
            "put": {
                "summary": "Put Note",
                "description": "Create or replace a note.",
                "parameters": [
                    {"name": "path", "in": "path", "required": True, "schema": {}}
                ],
                "requestBody": {
                    "content": {"text/markdown": {"schema": {"type": "string"}}}
                },
                "responses": {"200": {"description": "OK"}},
            },
            "post": {
                "summary": "Create Token",
                "responses": {
                    "201": {
                        "description": "Created",
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/NoteMeta"}
                            }
                        },
                    }
                },
            },
            "get": {
                "summary": "Get Note Endpoint",
                "responses": {"200": {"description": "OK"}},
            },
        },
    },
    "components": {
        "schemas": {
            "NoteMeta": {
                "properties": {
                    "path": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "updated": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": ["path", "tags"],
            }
        }
    },
}


def test_lists_each_route_under_its_area() -> None:
    page = render(SCHEMA)
    assert "## Notes" in page
    assert "## Search" in page
    assert "### `GET /api/search`" in page
    assert page.index("### `GET /api/notes/{path}`") < page.index(
        "### `PUT /api/notes/{path}`"
    )


def test_lists_parameters_bodies_and_responses() -> None:
    page = render(SCHEMA)
    assert "| `q` | query | no | string |" in page
    assert "| `path` | path | yes | any |" in page
    assert "Request body: `text/markdown` (string)" in page
    assert "Returns: array of [`NoteMeta`](#notemeta)" in page


def test_uses_cleaned_summaries_not_developer_docstrings() -> None:
    page = render(SCHEMA)
    assert "Create or replace a note." not in page
    assert "\nPut note\n" in page
    assert "\nGet note\n" in page


def test_introduces_known_areas() -> None:
    page = render(SCHEMA)
    assert "## Notes\n\nRead, create, update, move and delete notes" in page


def test_lists_schemas_with_required_fields() -> None:
    page = render(SCHEMA)
    assert "### NoteMeta" in page
    assert "| `tags` | array of string | yes |" in page
    assert "| `updated` | string or null | no |" in page


def test_files_vault_routes_under_their_kind() -> None:
    schema: dict[str, Any] = {
        "paths": {
            "/api/v/{vault}/tasks": {"get": {"summary": "Tasks Endpoint"}},
            "/api/vaults": {"get": {"summary": "List Vaults"}},
        }
    }
    page = render(schema)
    assert "## Tasks\n\nTasks collected from every note." in page
    assert "### `GET /api/v/{vault}/tasks`" in page
    assert "## Vaults\n\nThe vaults you can use" in page
    assert "## V\n" not in page


def test_says_bare_paths_mean_the_main_vault() -> None:
    assert "always serve the\nmain vault" in render(SCHEMA)


def test_output_is_stable() -> None:
    assert render(SCHEMA) == render(SCHEMA)


def test_shows_the_body_of_201_responses() -> None:
    page = render(SCHEMA)
    section = page.split("### `POST /api/notes/{path}`")[1].split("###")[0]
    assert "Returns: [`NoteMeta`](#notemeta)" in section


def test_an_open_object_field_reads_as_a_map_of_any() -> None:
    """`dict[str, object]` becomes `additionalProperties: true`, a bare bool."""
    schema: dict[str, Any] = {
        "paths": {},
        "components": {
            "schemas": {
                "Entry": {
                    "properties": {
                        "detail": {
                            "anyOf": [
                                {"type": "object", "additionalProperties": True},
                                {"type": "null"},
                            ]
                        }
                    }
                }
            }
        },
    }

    assert "| `detail` | map of any or null | no |" in render(schema)
