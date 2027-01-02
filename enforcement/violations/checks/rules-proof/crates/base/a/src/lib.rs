// proof
#[derive(Debug, Default)] //~ R-8
pub struct StopProof {
    pub epoch: u64, //~ R-8
}

impl<'de> serde::Deserialize<'de> for StopProof {} //~ R-8
