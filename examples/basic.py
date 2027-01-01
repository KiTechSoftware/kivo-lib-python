from kivo import canonical, format_source, read, validate

value, schemas = read("server { port = 8080 }")
print(value.data["", "server"].data["", "port"].data)
print(canonical(value))
print(format_source("server { port = 8080 }", "inline"))
assert not validate(
    value,
    schemas,
    associations=[
        {"format": "kivo", "inline": 'properties { server { type = "object" } }'}
    ],
)
