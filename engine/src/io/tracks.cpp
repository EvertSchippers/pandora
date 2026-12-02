#include "io/tracks.h"

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <bit>
#include <cmath>
#include <cstring>
#include <fstream>
#include <utility>

#include "core/errors.h"

namespace pandora {

static_assert(std::endian::native == std::endian::little, "tracks.bin is little-endian");

namespace {
constexpr size_t kHeader = 16;
}

TracksFile::TracksFile(const std::string& path) {
  int fd = ::open(path.c_str(), O_RDONLY);
  if (fd < 0) throw ProblemError("cannot open tracks file '" + path + "'");
  struct stat st {};
  if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
    ::close(fd);
    throw ProblemError("cannot stat tracks file '" + path + "'");
  }
  const size_t size = size_t(st.st_size);
  if (size < kHeader) {
    ::close(fd);
    throw ProblemError("tracks file '" + path + "' is truncated (no header)");
  }
  void* m = ::mmap(nullptr, size, PROT_READ, MAP_PRIVATE, fd, 0);
  ::close(fd);
  if (m == MAP_FAILED) throw ProblemError("cannot map tracks file '" + path + "'");
  map_ = m;
  map_size_ = size;

  const char* p = static_cast<const char*>(m);
  uint32_t version;
  uint64_t n;
  std::memcpy(&version, p + 4, 4);
  std::memcpy(&n, p + 8, 8);
  auto fail = [&](const std::string& msg) {
    ::munmap(map_, map_size_);
    map_ = nullptr;
    throw ProblemError("tracks file '" + path + "': " + msg);
  };
  if (std::memcmp(p, "PTRK", 4) != 0) fail("bad magic (expected PTRK)");
  if (version != 1) fail("unsupported version " + std::to_string(version));
  if (n > (size - kHeader) / sizeof(TrackRecord) || kHeader + n * sizeof(TrackRecord) != size)
    fail("size does not match n_records = " + std::to_string(n));
  records_ = reinterpret_cast<const TrackRecord*>(p + kHeader);  // offset 16: 4-byte aligned
  n_ = size_t(n);
  for (size_t i = 0; i < n_; ++i) {
    const TrackRecord& r = records_[i];
    if (!std::isfinite(r.bx) || !std::isfinite(r.by) || !std::isfinite(r.bz))
      fail("record " + std::to_string(i) + " has a non-finite bearing");
    const double norm2 = double(r.bx) * r.bx + double(r.by) * r.by + double(r.bz) * r.bz;
    if (norm2 < 0.25 || norm2 > 4.0) fail("record " + std::to_string(i) + " bearing is not a unit vector");
    if (i > 0) {
      const TrackRecord& q = records_[i - 1];
      if (q.frame_index > r.frame_index ||
          (q.frame_index == r.frame_index && q.track_id >= r.track_id))
        fail("records are not sorted by (frame_index, track_id) at record " + std::to_string(i));
    }
  }
}

TracksFile::~TracksFile() {
  if (map_) ::munmap(map_, map_size_);
}

TracksFile::TracksFile(TracksFile&& o) noexcept { *this = std::move(o); }

TracksFile& TracksFile::operator=(TracksFile&& o) noexcept {
  if (this != &o) {
    if (map_) ::munmap(map_, map_size_);
    map_ = std::exchange(o.map_, nullptr);
    map_size_ = std::exchange(o.map_size_, 0);
    records_ = std::exchange(o.records_, nullptr);
    n_ = std::exchange(o.n_, 0);
  }
  return *this;
}

void TracksFile::write(const std::string& path, const TrackRecord* records, size_t n) {
  std::ofstream f(path, std::ios::binary | std::ios::trunc);
  if (!f) throw std::runtime_error("cannot write '" + path + "'");
  const uint32_t version = 1;
  const uint64_t count = n;
  f.write("PTRK", 4);
  f.write(reinterpret_cast<const char*>(&version), 4);
  f.write(reinterpret_cast<const char*>(&count), 8);
  f.write(reinterpret_cast<const char*>(records), std::streamsize(n * sizeof(TrackRecord)));
  if (!f) throw std::runtime_error("cannot write '" + path + "'");
}

}  // namespace pandora
