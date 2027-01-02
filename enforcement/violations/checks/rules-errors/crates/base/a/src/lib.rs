//= R-9
fn a() { match f() { Ok(v) => v, Err(_) => 0 }; } //~ R-9
fn b() { if let Ok(v) = f() { g(v) } } //~ R-9
fn c() { let Ok(v) = f() else { return }; } //~ R-9
fn d() { if let Some(v) = f() { g(v) } }
fn e() { match f() { Ok(v) => v, Err(error) => log(error) }; }
