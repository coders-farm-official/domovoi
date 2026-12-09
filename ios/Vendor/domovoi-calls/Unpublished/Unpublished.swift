// Calls from away's native library isn't published yet (README.md beside
// Package.swift): this empty module stands in for it, so DomovoiKit builds,
// `canImport(DomovoiCallsFFI)` is false and away calling stays hidden. Set
// DOMOVOI_CALLS_XCFRAMEWORK to a local build to get the real one.
