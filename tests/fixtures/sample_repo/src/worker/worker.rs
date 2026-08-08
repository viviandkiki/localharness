use std::collections::HashMap;
pub use crate::errors::WorkerError;
extern crate serde;
mod retry;

pub struct Worker;

enum State {
    Idle,
}

trait Runnable {
    fn run(&self);
}

impl Worker {
    pub async fn process(&self) {}
}
