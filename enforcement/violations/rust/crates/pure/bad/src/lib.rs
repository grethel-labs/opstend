//! Pure crate, every line is a violation.
//= R-7
pub fn f_read() { drop(std::fs::read("x")); } //~ disallowed_methods
pub fn f_read_to_string() { drop(std::fs::read_to_string("x")); } //~ disallowed_methods
pub fn f_read_dir() { drop(std::fs::read_dir("x")); } //~ disallowed_methods
pub fn f_read_link() { drop(std::fs::read_link("x")); } //~ disallowed_methods
pub fn f_create_dir() { drop(std::fs::create_dir("x")); } //~ disallowed_methods
pub fn f_create_dir_all() { drop(std::fs::create_dir_all("x")); } //~ disallowed_methods
pub fn f_remove_file() { drop(std::fs::remove_file("x")); } //~ disallowed_methods
pub fn f_remove_dir() { drop(std::fs::remove_dir("x")); } //~ disallowed_methods
pub fn f_metadata() { drop(std::fs::metadata("x")); } //~ disallowed_methods
pub fn f_symlink_metadata() { drop(std::fs::symlink_metadata("x")); } //~ disallowed_methods
pub fn f_exists() { drop(std::fs::exists("x")); } //~ disallowed_methods
pub fn f_canonicalize() { drop(std::fs::canonicalize("x")); } //~ disallowed_methods
pub fn f_rename() { drop(std::fs::rename("x", "y")); } //~ disallowed_methods
pub fn f_copy() { drop(std::fs::copy("x", "y")); } //~ disallowed_methods
pub fn f_hard_link() { drop(std::fs::hard_link("x", "y")); } //~ disallowed_methods
pub fn sp(p: std::fs::Permissions) { drop(std::fs::set_permissions("x", p)); } //~ disallowed_methods
pub fn p_exists(p: &std::path::Path) { let _x = p.exists(); } //~ disallowed_methods
pub fn p_try_exists(p: &std::path::Path) { let _x = p.try_exists(); } //~ disallowed_methods
pub fn p_is_file(p: &std::path::Path) { let _x = p.is_file(); } //~ disallowed_methods
pub fn p_is_dir(p: &std::path::Path) { let _x = p.is_dir(); } //~ disallowed_methods
pub fn p_metadata(p: &std::path::Path) { let _x = p.metadata(); } //~ disallowed_methods
pub fn p_canonicalize(p: &std::path::Path) { let _x = p.canonicalize(); } //~ disallowed_methods
pub fn p_read_dir(p: &std::path::Path) { let _x = p.read_dir(); } //~ disallowed_methods
pub fn pid() -> u32 { std::process::id() } //~ disallowed_methods
pub fn th() { drop(std::thread::Builder::new()); } //~ disallowed_methods
pub fn now() -> std::time::SystemTime { std::time::SystemTime::now() } //~ disallowed_methods
pub fn t0(x: &std::fs::File) { std::hint::black_box(x); } //~ disallowed_types
pub fn t1(x: &std::fs::OpenOptions) { std::hint::black_box(x); } //~ disallowed_types
pub fn t2(x: &std::net::TcpStream) { std::hint::black_box(x); } //~ disallowed_types
pub fn t3(x: &std::net::TcpListener) { std::hint::black_box(x); } //~ disallowed_types
pub fn t4(x: &std::net::UdpSocket) { std::hint::black_box(x); } //~ disallowed_types
pub fn t5(x: &std::os::unix::net::UnixStream) { std::hint::black_box(x); } //~ disallowed_types
pub fn t6(x: &std::os::unix::net::UnixListener) { std::hint::black_box(x); } //~ disallowed_types
pub fn t7(x: &std::os::unix::net::UnixDatagram) { std::hint::black_box(x); } //~ disallowed_types
pub fn t8(x: &std::sync::Mutex<u8>) { std::hint::black_box(x); } //~ disallowed_types
pub fn t9(x: &std::sync::RwLock<u8>) { std::hint::black_box(x); } //~ disallowed_types
pub fn t10(x: &std::collections::HashMap<u8,u8>) { std::hint::black_box(x); } //~ disallowed_types
pub fn t11(x: &std::collections::HashSet<u8>) { std::hint::black_box(x); } //~ disallowed_types
