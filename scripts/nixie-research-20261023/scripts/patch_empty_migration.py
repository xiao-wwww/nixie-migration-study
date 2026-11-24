from pathlib import Path
p = Path('/home/biubiu/Nixie/src/daemon/src/runtime/migration/execution.rs')
text = p.read_text()
marker = '    pub fn json_summary(&self) -> String {\n'
addition = '''    /// A present incoming specification can still contain no handles at all.
    /// Such a task needs no channels or workers and must complete immediately.
    fn has_work(&self) -> bool {
        self.out_from_gpu.iter().any(|(_, spec, _, _)| spec.device_map.values().any(|entries| !entries.is_empty()))
            || self.into_gpu.as_ref().is_some_and(|(_, spec, _, _)| spec.device_map.values().any(|entries| !entries.is_empty()))
            || !self.storage_to_shm.is_empty()
            || !self.hostmem_to_shm.is_empty()
            || !self.shm_to_backend.is_empty()
            || !self.storage_to_hostmem.is_empty()
            || !self.hostmem_to_storage.is_empty()
    }

'''
assert text.count(marker) == 1
text = text.replace(marker, addition + marker)
marker = '    pub async fn run(mut self) {\n'
assert text.count(marker) == 1
text = text.replace(marker, marker + '''        // Mitigation for an observed zero-plan wait: do not create workers or
        // channel lifetimes when there is no data in any direction.
        if !self.has_work() {
            tracing::debug!("No migration needed");
            return;
        }
''')
marker = '    struct TestBuffers {\n'
test = '''    #[test]
    fn empty_task_detection_includes_gpu_and_every_backend_direction() {
        fn empty() -> DataMigrationTask<(), ()> {
            DataMigrationTask::new(Vec::new(), None, Vec::new(), Vec::new(), HashMap::new(), Vec::new(), Vec::new(), ())
        }
        fn spec(entries: Vec<MigrationSpecEntry>) -> MigrationSpec {
            MigrationSpec { device_map: HashMap::from([(GlobalDeviceId(0), entries)]) }
        }
        let mapping = Arc::new(DeviceOrdinalMapping::from_real_to_visible_map(HashMap::new()));
        let buffer = buffer_id(0);
        let entry = MigrationSpecEntry { size: buffer.size, handle_idx: buffer.block_id, ready_for_pcie_xfer: true };
        let mut task = empty();
        assert!(!task.has_work());
        task.into_gpu = Some((1, spec(Vec::new()), (), mapping.clone()));
        task.out_from_gpu.push((2, spec(Vec::new()), (), mapping.clone()));
        assert!(!task.has_work());
        task.into_gpu.as_mut().unwrap().1.device_map.get_mut(&GlobalDeviceId(0)).unwrap().push(entry.clone());
        assert!(task.has_work());
        task = empty();
        task.out_from_gpu.push((2, spec(vec![entry]), (), mapping));
        assert!(task.has_work());
        for direction in 0..5 {
            let mut task = empty();
            match direction {
                0 => task.storage_to_shm.push(buffer.clone()),
                1 => task.hostmem_to_shm.push(buffer.clone()),
                2 => { task.shm_to_backend.insert(buffer.clone(), BufferLocation::HostMem); },
                3 => task.storage_to_hostmem.push(buffer.clone()),
                _ => task.hostmem_to_storage.push(buffer.clone()),
            }
            assert!(task.has_work(), "nonempty backend direction {}", direction);
        }
    }

'''
assert text.count(marker) == 1
text = text.replace(marker, test + marker)
p.write_text(text)
print('zero-work early return + pure task-shape unit test applied')
