//! `roundtrip FOLDER`: load a project, and print its project.json as `save` would write it, then its fingerprint.
fn main() {
    let folder = std::env::args().nth(1).expect("a project's folder");
    let project = zpkt_base::Project::load(folder).expect("a project");
    println!("{}", zpkt_base::json::dumps(&project.data, zpkt_base::json::FILE));
    println!("{}", zpkt_base::fingerprint(&[project.data]));
}
