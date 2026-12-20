fn main() {
    // rust-embed needs the folder to exist, and cargo reruns this script and
    // re-embeds the UI whenever `pnpm build` rewrites it.
    std::fs::create_dir_all("web/dist").expect("create web/dist");
    println!("cargo::rerun-if-changed=web/dist");
}
