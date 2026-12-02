// Compile-time check that the hand-written wire types (api-types.ts) agree with
// contracts/openapi.yaml. `api-generated.ts` is generated from the OpenAPI file
// (`npm run api:generate`; CI fails when it is stale: `npm run api:check`).
//
//   responses: what the server may send (generated) must be acceptable to the UI's type;
//   requests:  what the UI may send (hand-written) must be acceptable to the server's schema.
//
// Nothing here exists at run time; `tsc` (npm run typecheck / build) fails on a mismatch.
import type { components } from './api-generated';
import type * as T from './api-types';

type S = components['schemas'];
/** Compiles only when `Source` is assignable to `Target`; the compiler error names the difference. */
type Accepts<Source extends Target, Target> = Source extends Target ? true : true;
/**
 * Fixed-length tuples of the UI (`Vec3`, `Pixel`, …) are plain arrays here: the generator does not
 * represent `minItems`/`maxItems` reliably, and the lengths are enforced by the server's validation.
 * Feature `geometry` is skipped: the UI keeps it as an open record keyed by the field names that
 * `GET /capabilities` announces (generic tools for annotation types it does not know), while the
 * OpenAPI file lists the three v1 shapes.
 */
type Arrays<X> = X extends readonly unknown[]
  ? Arrays<X[number]>[]
  : X extends object
    ? { [K in keyof X]: K extends 'geometry' ? unknown : Arrays<X[K]> }
    : X;
/**
 * Type enumerations (camera model, annotation type, …) are deliberately open strings in the UI:
 * its menus are built from `GET /capabilities`, so a type the server adds works without a UI
 * change. Requests are therefore compared with the enumerations widened to `string`.
 */
type Open<X> = X extends string
  ? string
  : X extends readonly unknown[]
    ? Open<X[number]>[]
    : X extends object
      ? { [K in keyof X]: K extends 'geometry' ? unknown : Open<X[K]> }
      : X;

export type ResponseChecks = [
  Accepts<S['Video'], Arrays<T.Video>>,
  Accepts<S['FrameInfo'], Arrays<T.FrameInfo>>,
  Accepts<S['Trail'], Arrays<T.Trail>>,
  Accepts<S['Feature'], Arrays<T.Feature>>,
  Accepts<S['ObjectInfo'], Arrays<T.ObjectInfo>>,
  Accepts<S['Annotation'], Arrays<T.Annotation>>,
  Accepts<S['CameraObservation'], Arrays<T.CameraObservation>>,
  Accepts<S['ScaleObservation'], Arrays<T.ScaleObservation>>,
  Accepts<S['Solve'], Arrays<T.Solve>>,
  Accepts<S['VideoSolution'], Arrays<T.VideoSolution>>,
  Accepts<S['Capabilities'], Arrays<T.Capabilities>>,
  Accepts<S['Health'], Arrays<T.Health>>,
  Accepts<S['UploadStatus'], Arrays<T.UploadStatus>>,
];

export type RequestChecks = [
  Accepts<Arrays<T.VideoCreate>, Open<S['VideoCreate']>>,
  Accepts<Arrays<T.AnnotationCreate>, Open<S['AnnotationCreate']>>,
  Accepts<Arrays<T.CameraObservationIn>, Open<S['CameraObservationIn']>>,
  Accepts<Arrays<T.ScaleObservationIn>, Open<S['ScaleObservationIn']>>,
];

// Server-Sent Event payloads are documented in the OpenAPI descriptions only (SSE has no schema
// there); `Progress` and `ThumbnailEvent` are covered by the server's own tests.
