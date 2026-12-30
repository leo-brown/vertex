# Vertex

Vertex is a self-hosted library for 3D printing projects. Inspect STL assemblies, isolate parts, switch to print orientation, and keep design notes, source files and hardware checklists together. The viewer runs locally with bundled Three.js and a Python standard-library server.

## Start a library

Use Python 3.10 or newer and a browser with WebGL 2.

```sh
git clone https://github.com/leo-brown/vertex.git
cd vertex
python3 -m vertex --open
```

Open [Vertex on port 8765](http://127.0.0.1:8765/) if the browser does not open automatically. The first run creates an empty `data/` directory. Stop the server with Ctrl+C.

## Add and edit projects

- The home page shows a searchable project gallery. Open a card to inspect its model, or use **All projects** to return. Links with a project and part open that selection directly.
- **Full screen** expands the 3D viewer with its camera, appearance and exploded view controls. Use **Exit full screen** or Escape to return to the project.
- **Add project → STL** creates a single-part project. Choose a name and upload the mesh. Vertex uses the supplied coordinates for both assembly and print views.
- **Add project → ZIP** imports a multi-part project. Put one `project.json` at the archive root or inside one enclosing directory. Include all referenced files. Vertex imports only files declared in the manifest.
- **Edit metadata** lets you change a project's name, category, status, version, description, tags and notes. Switch to the JSON editor for part names, quantities, colours, hardware, print settings and other manifest fields. Keep the project ID and use the original project's declared files.
- **Edit metadata → Model credits and licence** records the creator, original model URL, licence, licence URL and changes. These details appear alongside the project title and travel with the effective manifest in its optional `attribution` object.
- **Overview → project.json** opens the effective manifest with your edits. **Shopping list** saves purchase flags independently of the design.

**Categories** group projects in the gallery. Choose an existing category or type a new one when uploading or editing a project. A blank upload field keeps the category in a ZIP manifest. Clear the field in Edit metadata to remove a category. Use the optional top-level `category` string in `project.json` for a single category of up to 80 characters. Search includes category names.

Uploads support binary and ASCII STL. Each upload is limited to 100 MiB. ZIPs may contain up to 1,024 entries and 256 MiB uncompressed. Duplicate project IDs are rejected. If another editor saves first, reopen the editor to load the latest revision.

## Assemble a ZIP

Copy [the sample manifest](examples/project.json) into a working folder and place your own `ring.stl` beside it. Change the name, ID and part details as needed. Compress the two files together. For an assembly, give each part a unique ID and use STL files in a common coordinate system.

To offer a slicer project alongside a printable part, add an entry such as `{"label":"Plate with magnet pause","path":"print/plate.3mf","part_id":"plate"}` to `files`. Match `part_id` to the part’s ID. The first matching 3MF becomes the primary download. Keep the STL in `print` for the interactive preview.

The [project schema](schemas/project.schema.json) documents optional metadata and file references. Paths are relative to the manifest and use forward slashes. All dimensions use millimetres. A part may have separate `assembly` and `print` meshes, a downloadable STEP file in `cad`, and an `explode` offset. Set `printable` to false for reference geometry. Vertex displays supplied models and metadata. Generate CAD and slice prints with your usual tools.

## Host a private library

```sh
python3 -m vertex --root /srv/models --state-dir /var/lib/vertex \
  --port 8765 --public-origin https://vertex.example.org
```

The library root must exist. With no `library.json`, Vertex reads a root `project.json` if present and discovers manifests under `projects/`. Use the [library schema](schemas/library.schema.json) for explicit folders, discovery paths and aliases. Refresh the browser after changing files on disk.

The state directory defaults to `<root>/.workshop-state`. Give the service account write access to this directory and read access to the library. Back up both directories. State contains:

- `projects/<id>/` for uploaded manifests and their assets.
- `metadata/<id>.json` for changed and removed manifest fields. These overrides take precedence over the original fields.
- `<id>.json` for purchase flags.

Keep the checkout separate from private data. To update, stop the service, run `git pull --ff-only` in the checkout and restart it.

Vertex binds to loopback. For remote access, use a dedicated HTTPS reverse proxy with authentication or a trusted network allowlist. Everyone with access can read and edit the library. Set `--public-origin` to the exact browser origin. Forward all paths to `http://127.0.0.1:8765` with the backend Host header and the original Origin header. Allow 100 MiB request bodies. For Apache, use `ProxyPreserveHost Off` and `ProxyPass` with a matching `ProxyPassReverse`.

### Multiple libraries on one port

Append `--site https://demo.example.org /srv/demo-models /var/lib/vertex-demo` to the server command to add another library. Create each library root first and give every site its own state directory. Repeat `--site` for additional hostnames.

For each additional Apache vhost, set `ProxyPreserveHost On` and proxy to the same loopback port. Vertex matches the configured hostname and checks writes against that site's origin. Keep access controls on each vhost. The default library also accepts the loopback Host header for local access and health checks.

For a public viewer, append `--read-only-site https://demo.example.org` using that site's exact configured origin. Vertex hides editing controls and rejects uploads, metadata writes and purchase updates for that site. Limit the public vhost to GET and HEAD requests and use a dedicated library containing only the files you want to publish.

### Unix socket with systemd

To serve Vertex without a TCP listener, use a systemd socket unit with the same name as the service. Replace `--port 8765` with `--socket-fd 3` in the service and keep `--public-origin`. Configure the socket unit to pass a single listening socket to Vertex.

```ini
[Socket]
ListenStream=/run/vertex.sock
SocketUser=vertex
SocketGroup=www-data
SocketMode=0660

[Install]
WantedBy=sockets.target
```

Use your service account and Apache's group. Enable the socket unit and set `ProxyPreserveHost On` on every vhost, including the default library. Apache's proxy target uses a URL for HTTP framing and a filesystem path for the connection.

```apache
ProxyPass / unix:/run/vertex.sock|http://localhost/
ProxyPassReverse / http://localhost/
```

## Development

```sh
python3 -m unittest discover -s tests
node --test tests/*.mjs
```

The Python tests use temporary libraries and loopback ports. The JavaScript tests use Node.js 22 or newer. Runtime code lives in `vertex/`, browser assets in `vertex/static/`, and test fixtures in `tests/`.

Vertex is [MIT licensed](LICENSE). The bundled Three.js distribution includes its own [license](vertex/static/vendor/LICENSE) and [version details](vertex/static/vendor/VERSION).
