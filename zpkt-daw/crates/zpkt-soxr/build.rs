fn main() {
    println!("cargo:rerun-if-changed=libsoxr");
    let mut build = cc::Build::new();
    build.include("libsoxr").define("SOXR_LIB", "0").warnings(false).opt_level(3);
    for name in ["soxr", "data-io", "dbesi0", "filter", "cr", "cr64", "fft4g64"] {
        build.file(format!("libsoxr/{name}.c"));
    }
    build.compile("zpkt_soxr");
    println!("cargo:rustc-link-lib=m");
}
