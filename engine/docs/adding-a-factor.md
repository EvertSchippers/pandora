# Adding a factor

A factor is one self-registering translation unit. Nothing central is edited: the registry
drives problem parsing, graph construction, `pandora-engine capabilities`, the generated
`contracts/problem.schema.json` and the per-factor residual report.

The worked example is the demonstration factor `plane_point` ("a point of one object lies on a
plane of another object"). Everything it needed:

| File | Change |
|---|---|
| `engine/src/factors/plane_point.cpp` | new: the factor |
| `engine/tests/test_plane_point.cpp` | new: its test |
| `engine/CMakeLists.txt` | one line in `PANDORA_FACTOR_SOURCES` (the build list) |
| `engine/tests/CMakeLists.txt` | one line in the test sources |
| `contracts/problem.schema.json` | regenerated (the schema fragment comes from `info()`) |

## 1. Write the factor

```cpp
// engine/src/factors/plane_point.cpp
#include "factors/common.h"

namespace pandora {
namespace {

class PlanePointFactor final : public AutoDiffFactor<PlanePointFactor, /*residuals*/ 1, /*max ambient*/ 14> {
 public:
  // (a) What the factor is called in JSON and which fields it has.
  static FactorInfo info() {
    FactorInfo i;
    i.description = "a point of one object lies on a plane of another object";
    i.fields = {{"object", "object", "object that owns the plane"},
                {"normal", "vec3", "plane normal in the object frame (need not be unit length)"},
                {"offset", "number", "plane offset along the unit normal (m): normal · x = offset"},
                {"point_object", "object", "object that owns the point"},
                {"point_offset", "vec3", "point in the frame of point_object (m)"},
                {"sigma", "positive", "standard deviation of the point-to-plane distance (m)"}};
    i.residual_dim = 1;
    return i;
  }

  // (b) Parse the factor's own JSON object and name the vertices it connects.
  PlanePointFactor(const nlohmann::json& j, BuildContext& ctx)
      : plane_object_(ctx.object(fieldString(j, "object"))),
        point_object_(ctx.object(fieldString(j, "point_object"))),
        normal_(fieldBearing(j, "normal")),
        offset_(fieldNumber(j, "offset")),
        point_(fieldVec3(j, "point_offset")),
        sigma_(fieldPositive(j, "sigma")) {
    addSlot(plane_object_);   // x[0]
    addSlot(point_object_);   // x[1]
  }

  // (c) The error function, generic in the scalar type. Divide by sigma: residuals are whitened.
  template <class T>
  void residual(const T* const* x, T* r) const {
    const Vec3T<T> p_world = transformPoint(x[1], constVec<T>(point_));
    const Vec3T<T> p_plane = rotationFromQuat(x[0]).transpose() * (p_world - vec3(x[0] + 4));
    r[0] = (constVec<T>(normal_).dot(p_plane) - T(offset_)) / T(sigma_);
  }

 private:
  ObjectVertex *plane_object_, *point_object_;
  Vec3 normal_;
  double offset_;
  Vec3 point_;
  double sigma_;
};

// (d) Register it.
PANDORA_REGISTER_FACTOR("plane_point", PlanePointFactor);

}  // namespace
}  // namespace pandora
```

### What the pieces mean

**`info()`** — `fields` lists the JSON fields besides `id` and `type`. The `kind` of a field
decides its schema and is shown in `capabilities`:

| kind | JSON | read with |
|---|---|---|
| `frame`, `feature`, `object` | string id | `fieldString` + `ctx.frame(...)`, `ctx.feature(...)`, `ctx.object(...)` |
| `vec3` | `[x,y,z]` | `fieldVec3` |
| `bearing` | `[x,y,z]`, non-zero, normalised on read | `fieldBearing` |
| `number` | number | `fieldNumber` |
| `positive` | number > 0 (sigmas, distances) | `fieldPositive` |

Other flags: `robust_default = true` wraps the factor in a Huber kernel (`options.huber_delta`),
which is what annotation-type factors want; `dense_prior = true` marks factors generated for
every frame (they do not force their frames to be keyframes when `keyframe_stride` is used).

**The constructor** — throw `ProblemError` for anything wrong with the parameters (the field
helpers already do); the message is reported as `factor '<id>' (<type>): <message>`.
`BuildContext` resolves ids:

- `ctx.frame(id)` → `FrameRef{trail, frame}`. A factor on the *world* pose of a frame adds both
  slots, `addSlot(ref.trail); addSlot(ref.frame);`, and uses `WorldPoseT<T> cam(x[i], x[i+1])`
  (`cam.R` = `R_world_frame`, `cam.c` = camera centre, `cam.toCamera(p_world)`). A factor that
  only looks at trail-internal motion adds `ref.frame` alone (see `motion_smoothness_prior`).
- `ctx.feature(id, "edge_line")` → `FeatureRef{object, geometry}`; add `ref.object` and
  `ref.geometry->block()`. The geometry vertex is fixed unless the feature is `free`, so the same
  code handles given and estimated geometry.
- `ctx.object(id)` → the object's pose vertex.

**`residual`** — `x[i]` points to the *ambient* parameters of slot `i`:

| vertex | ambient layout |
|---|---|
| trail `S_world_trail` | `qw qx qy qz tx ty tz s` |
| frame `T_trail_frame`, object `T_world_object` | `qw qx qy qz tx ty tz` |
| `point_feature` geometry | `x y z` |
| `edge_line` geometry | `point(3) direction(3)` |
| `cylinder_silhouette` geometry | `origin(3) axis(3) radius` |

Use the helpers in `core/geometry.h` (`rotationFromQuat`, `transformPoint`, `WorldPoseT`,
`yawOf` / `pitchOf` / `rollOf`, `wrapAngle`) so the conventions of `contracts/README.md` §1 are
applied in exactly one place. Jacobians come from automatic differentiation (ceres-style jets)
chained with each vertex' own `plusJacobian`, so the factor never needs to know how a vertex is
perturbed. `MaxAmbient` (third template argument) must be at least the sum of the ambient sizes
of all slots. A factor with a hand-written Jacobian derives from `Factor` directly and
implements `evaluate` (see `GaugePriorFactor` in `solve/optimize.cpp`); the bulk `track_bearing`
edge is the only one that bypasses the generic edge altogether.

**Optional: `alignHints`** — the closed-form align stage only looks at generic hints
(`AlignHints` in `core/factor.h`: rays to object points, viewing planes, known camera positions,
up vectors, yaws, distances). A factor that can describe its observation in those terms gets
used for the initial alignment; one that cannot (like `plane_point`) simply takes part in the
joint optimisation.

## 2. Add it to the build list

```cmake
# engine/CMakeLists.txt
set(PANDORA_FACTOR_SOURCES
  ...
  src/factors/plane_point.cpp
)
```

Factors are linked as objects, not from a static archive, so the registration runs even though
nothing references the file.

## 3. Test it

`engine/tests/test_plane_point.cpp` uses `MiniWorld` (`tests/mini_world.h`), a tiny random world
that implements `BuildContext`:

```cpp
TEST_CASE("plane_point: zero on the plane, signed distance off it, Jacobian", "[factors][plane_point]") {
  MiniWorld w(11);
  ...
  auto f = w.make("plane_point", {{"object", "o0"}, {"normal", jv(n)}, {"offset", offset},
                                  {"point_object", "o1"}, {"point_offset", jv(in_o1)}, {"sigma", sigma}});
  REQUIRE(std::abs(f->residualNow()(0)) < 1e-9);             // zero residual at ground truth
  ...
  REQUIRE_THAT(g->residualNow()(0), WithinAbs(0.03 / sigma, 1e-9));   // known perturbation
  const FactorLinearization lin = linearize(*g);             // Jacobian vs numeric differentiation
  const auto num = numericJacobians(*g, lin);
  ...
}
```

Add the file to `engine/tests/CMakeLists.txt`. Independently of that, the registry-driven test
`"Jacobians of every registered factor match numeric differentiation"` in `test_factors.cpp`
builds random parameters from `info().fields` and checks every registered factor, including new
ones, without being edited.

## 4. Regenerate the schema

```sh
engine/build/pandora-engine schema problem > contracts/problem.schema.json
```

The test `"checked-in schemas match the registries"` (and the `schema_validation` ctest) fail
until this is done, so a factor cannot be added without its schema fragment.

## 5. Check

```sh
cmake --build --preset release -j3 && ctest --preset release
engine/build/pandora-engine capabilities      # "plane_point" is listed in "factors"
```

A problem can now contain

```json
{"id": "foot-on-pavement", "type": "plane_point",
 "object": "pavement", "normal": [0, 0, 1], "offset": 0.0,
 "point_object": "lamp_post", "point_offset": [0, 0, 0], "sigma": 0.02}
```

and the solution reports `{"id": "foot-on-pavement", "type": "plane_point", "chi2": …, "residual": […]}`.

## Adding a feature (geometry) type

Feature geometries follow the same pattern (`engine/src/features/*.cpp`): a vertex class deriving
from `AmbientVertex<TangentDim, AmbientDim>` and `GeometryVertex`, with `fromJson` / `toJson` /
`setDefault`, `oplusImpl` + `plusJacobian`, a JSON Schema fragment, and
`PANDORA_REGISTER_FEATURE_GEOMETRY("my_type", MyGeometryVertex)`. `tests/test_vertices.cpp`
checks the plus-Jacobian of every registered geometry numerically.
