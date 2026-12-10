# Third-party notices for Tachyron Python distributions

The Tachyron wheel and source distribution carry the project's MIT license.
They declare Python dependencies for separate installation. The base package
uses Pillow and psutil. The `api`, `remote`, `distributed`, and `stream` extras
add the API, gRPC and Protocol Buffers, Cassandra driver, and NATS client
dependencies. Exact resolutions depend on the chosen extras and platform.

Keep the license and notice files included with each installed distribution.
Look in its `.dist-info/licenses` directory and for legacy license files
recorded by the distribution. Pillow, grpcio, and other packages can carry
native code and additional notices beyond their Python license expression.
Any wheelhouse or image redistributing those packages must account for the
exact wheel contents, including bundled libraries and applicable attributions.

In Tachyron's Python container images, `/usr/share/doc/tachyron/` indexes the
installed Python and Debian components. The base CPython license is installed
with the interpreter. Debian copyright and licensing files are under
`/usr/share/doc/` and `/usr/share/common-licenses/`. Distributed images also
ship uv. Its original wheel license files remain installed with its metadata.
