// tracks.bin reader (contract §3). The file is memory-mapped and records are used in place.
#pragma once
#include <cstddef>
#include <cstdint>
#include <string>

namespace pandora {

struct TrackRecord {
  uint32_t track_id;
  uint32_t frame_index;
  float bx, by, bz;
};
static_assert(sizeof(TrackRecord) == 20, "tracks.bin record must be 20 bytes");

class TracksFile {
 public:
  TracksFile() = default;
  // Throws ProblemError when the file is missing, truncated, has a bad header or is not sorted
  // by (frame_index, track_id).
  explicit TracksFile(const std::string& path);
  ~TracksFile();
  TracksFile(TracksFile&& o) noexcept;
  TracksFile& operator=(TracksFile&& o) noexcept;
  TracksFile(const TracksFile&) = delete;
  TracksFile& operator=(const TracksFile&) = delete;

  size_t size() const { return n_; }
  const TrackRecord* data() const { return records_; }
  const TrackRecord& operator[](size_t i) const { return records_[i]; }

  static void write(const std::string& path, const TrackRecord* records, size_t n);

 private:
  void* map_ = nullptr;
  size_t map_size_ = 0;
  const TrackRecord* records_ = nullptr;
  size_t n_ = 0;
};

}  // namespace pandora
