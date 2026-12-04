# Semantic Map release operations

The public Worker binds only APP. Keep both R2 buckets private. The public API reads the immutable CPU release and the explicitly published GPU index. Human and AI verification have been retired by the owner. Their database backups stay private. The map health response advertises neither service.

## Release checks

Run compare.py --images against the old CPU origin and the Worker. Verify the source and destination TAR bytes and all lookup shards. Only then create the verified marker in the CPU release prefix. Confirm /api/ready and the actual Pages map. Keep the old backend and prior Pages assets available. To roll back, restore the previous runtime configuration in docs and frontend/public, including the redirect lists. Redirect the failed origin back to the previous service and check a browser with persisted settings.

## GPU persistence

Use an ephemeral working directory and the platform's managed storage identity. Set WORKSPACE_ROOT, R2_ENDPOINT and SEMANTIC_MAP_RESULT_OUTBOX for the backend and the persistence process. Use a new outbox per instance. Run python cloudflare/drain_results.py alongside the API. The opt-in job writer saves completed job descriptors there. The drain process copies scores, manifests and calibration records into private-results/v1 and checks readback. Keep the matching version of the geometry and tile index for regeneration. These objects are outside the public API.

Before terminating, stop accepting new work, wait for all scoring and calibration jobs to finish, and run the drain process with --once. Check that every completed job has a receipt and a complete.json in storage. A failed drain or missing receipt requires recovery before shutdown. An unexpected interruption before publication can lose in-flight work.

For an approved public result, run publish_result.py with the completed job JSON and --publish-public while the local API is still serving the revision. For calibrated text include --calibration with the full completed calibration response containing job_id and color_range. Use the normal job response, not a reduced progress response. The publisher reads tiles from loopback port 8000, checks each upload, and updates the public index conditionally. Never publish arbitrary user history. Check the exact revision and rendered tiles through the Worker after termination.

CPU search requests include_published=1 to show released text and reference results that cover the active cities. The default catalogue stays at 500. New GPU work uses the existing explicit backend selector. The Worker does not rent compute. The map operator must start a compatible GPU service before selecting it.
## Portable boundary results

On a fresh Pod with authorized access to both private inventories, use Python 3.12 with boto3, PyTorch, Triton, FastAPI, uvicorn, NumPy, SciPy, Shapely and pyproj. Run `python cloudflare/restore_boundary.py` from the checkout. It selects the December atlas dependencies and checks BLAKE2b-256 against the private inventory. The test restored 34.87 GB in 124 files. Budget additional temporary space for concurrent unpacking. Review restored Python sources before execution. No original network volume is required.

```bash
repo="$PWD"
root=/workspace/experiments/spatial_semantic_matching_20261127
export PYTHONPATH="$repo/cloudflare:$root/atlas_150m_release/build:$root/phase2_deep_dive:$root/ablation_shanghai_noise:$root"
export BOUNDARY_STREAM_CITIES=1 BOUNDARY_R2_ARCHIVE=1
cd "$repo/backend/boundary_live"
mkdir -p sessions
python -m uvicorn service:app --host 127.0.0.1 --port 18772
```

Use a protected gateway on 18771 for the Pages GPU selector. The streaming option keeps one target descriptor bank in VRAM at a time. The first request can compile kernels. The ready endpoint alone does not establish successful inference. Check a real polygon and its four rendered cities. Keep the private archive off public Workers.

For the frozen four-city geocheck v3 atlas, include the cloudflare directory on the boundary service Python path and set BOUNDARY_R2_ARCHIVE=1. The service writes the score binary and completion metadata to private-results/v1/boundaries/<id>/ and compares both objects on readback. Keep this endpoint behind an authenticated gateway. The private archive does not grant public replay.

For an explicitly approved result, call archive_boundary.archive(query, sessions_directory, release=True) from a trusted operator process. This verifies the binary before writing the public metadata last. Open the Pages map with ?view=atlas&query=<live_id> and omit the GPU selector after shutdown. The existing Worker serves only the two approved atlas keys. Do not release user polygons automatically. The public text publisher accepts SEMANTIC_MAP_LOCAL_PORT when loopback inference uses a nondefault port.

