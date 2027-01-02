//= R-16
async fn a() {
    tokio::select! { //~ R-16
        () = one() => {}
    }
    // cancel safe: one() has no state
    tokio::select! {
        () = one() => {}
    }
}
