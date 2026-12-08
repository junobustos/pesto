use cap_fs_ext::{FollowSymlinks, OpenOptionsFollowExt, OpenOptionsMaybeDirExt};
use cap_std::fs::{Dir, OpenOptions};
use flate2::{write::GzEncoder, Compression};
use std::fs;
use std::io::{Cursor, Read};
use std::path::{Path, PathBuf};
use tar::{Builder, Header};

const MAX_BYTES: u64 = 25 * 1024 * 1024;
const MAX_FILES: usize = 10_000;

fn ignored(name: &str) -> bool {
    name.starts_with('.')
        || name.eq_ignore_ascii_case("thumbs.db")
        || name.eq_ignore_ascii_case("desktop.ini")
}

fn open_child(
    dir: &Dir,
    name: &std::ffi::OsStr,
    is_dir: bool,
) -> Result<cap_std::fs::File, String> {
    let mut options = OpenOptions::new();
    options
        .read(true)
        .follow(FollowSymlinks::No)
        .maybe_dir(is_dir);
    dir.open_with(name, &options)
        .map_err(|_| "Cannot read a wiki item safely".into())
}

fn add_directory(
    dir: &Dir,
    relative: &Path,
    archive: &mut Builder<GzEncoder<Vec<u8>>>,
    count: &mut usize,
    total: &mut u64,
) -> Result<(), String> {
    let mut entries = dir
        .entries()
        .map_err(|_| "Cannot read wiki folder")?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| "Cannot read wiki folder")?;
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        let name = entry.file_name();
        let text = name.to_str().ok_or("Wiki paths must be valid UTF-8")?;
        if ignored(text) {
            continue;
        }
        let kind = entry.file_type().map_err(|_| "Cannot inspect wiki item")?;
        if kind.is_symlink() {
            continue;
        }
        let path = relative.join(&name);
        if kind.is_dir() {
            let opened = open_child(dir, &name, true)?;
            if !opened
                .metadata()
                .map_err(|_| "Cannot inspect wiki folder")?
                .is_dir()
            {
                return Err("Wiki folder changed during packing".into());
            }
            add_directory(
                &Dir::from_std_file(opened.into_std()),
                &path,
                archive,
                count,
                total,
            )?;
        } else if kind.is_file() {
            let mut file = open_child(dir, &name, false)?;
            let metadata = file.metadata().map_err(|_| "Cannot inspect wiki file")?;
            if !metadata.is_file() {
                return Err("Wiki file changed during packing".into());
            }
            *count += 1;
            *total = total
                .checked_add(metadata.len())
                .ok_or("Wiki folder is too large")?;
            if *count > MAX_FILES || *total > MAX_BYTES {
                return Err("Wiki folder exceeds the 25 MiB or 10,000 file limit".into());
            }
            let mut bytes = Vec::with_capacity(metadata.len() as usize);
            file.by_ref()
                .take(metadata.len() + 1)
                .read_to_end(&mut bytes)
                .map_err(|_| "Cannot read wiki file")?;
            if bytes.len() as u64 != metadata.len() {
                return Err("Wiki file changed during packing".into());
            }
            let mut header = Header::new_gnu();
            header.set_size(bytes.len() as u64);
            header.set_mode(0o600);
            header.set_mtime(0);
            header.set_uid(0);
            header.set_gid(0);
            header.set_cksum();
            archive
                .append_data(&mut header, path, Cursor::new(bytes))
                .map_err(|_| "Cannot pack wiki file")?;
        }
    }
    Ok(())
}

pub fn pack_wiki(root: &Path) -> Result<Vec<u8>, String> {
    let metadata = fs::symlink_metadata(root).map_err(|_| "Cannot read wiki folder")?;
    if !metadata.is_dir() || metadata.file_type().is_symlink() {
        return Err("Choose a directory, not a symbolic link".into());
    }
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_DIRECTORY);
    }
    let root_file = options
        .open(root)
        .map_err(|_| "Cannot read wiki folder safely")?;
    let dir = Dir::from_std_file(root_file);
    let mut archive = Builder::new(GzEncoder::new(Vec::new(), Compression::default()));
    add_directory(&dir, &PathBuf::new(), &mut archive, &mut 0, &mut 0)?;
    let encoder = archive
        .into_inner()
        .map_err(|_| "Cannot finish wiki archive")?;
    let bytes = encoder.finish().map_err(|_| "Cannot finish wiki archive")?;
    if bytes.len() as u64 > MAX_BYTES {
        return Err("Compressed wiki exceeds 25 MiB".into());
    }
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use uuid::Uuid;
    #[test]
    fn packs_files_and_ignores_junk_and_symlinks() {
        let root = std::env::temp_dir().join(format!("pesto-wiki-test-{}", Uuid::new_v4()));
        fs::create_dir_all(root.join(".obsidian")).unwrap();
        fs::write(root.join("note.md"), "synthetic").unwrap();
        fs::write(root.join(".obsidian/private"), "skip").unwrap();
        fs::write(root.join("Thumbs.db"), "skip").unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(root.join("note.md"), root.join("linked.md")).unwrap();
        let bytes = pack_wiki(&root).unwrap();
        let mut archive = tar::Archive::new(flate2::read::GzDecoder::new(&bytes[..]));
        let names: Vec<_> = archive
            .entries()
            .unwrap()
            .map(|entry| entry.unwrap().path().unwrap().to_string_lossy().to_string())
            .collect();
        assert_eq!(names, vec!["note.md"]);
        fs::remove_dir_all(root).unwrap();
    }
}
