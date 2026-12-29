fn main() {
    println!("cargo:rerun-if-changed=rubberband-3.3.0");
    let mut build = cc::Build::new();
    build.cpp(true).std("c++11").warnings(false).opt_level(3).include("rubberband-3.3.0");
    build.file("rubberband-3.3.0/single/RubberBandSingle.cpp").compile("zpkt_rubberband");
    if std::env::var("CARGO_CFG_TARGET_OS").is_ok_and(|os| os == "macos") {
        println!("cargo:rustc-link-lib=framework=Accelerate");
    }
}
