// Used only while Package.swift's `published` is false (a new version of
// calls from away's native library not published yet): this empty module
// stands in for it, so DomovoiKit builds,
// `canImport(DomovoiCallsFFI)` is false and away calling stays hidden. Set
// DOMOVOI_CALLS_XCFRAMEWORK to a local build to get the real one.
