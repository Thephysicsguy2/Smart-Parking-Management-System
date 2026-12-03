#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace {

struct Slot {
    std::string slot_id;
    std::string lane;
    std::string wheel_type;
    int is_ev_charger = 0;
    int distance_rank = 999;
    std::string status;
    int sensor_occupied = 0;
};

double round2(double value) {
    return std::round(value * 100.0) / 100.0;
}

std::vector<std::string> split(const std::string& input, char delim) {
    std::vector<std::string> parts;
    std::stringstream ss(input);
    std::string item;
    while (std::getline(ss, item, delim)) {
        parts.push_back(item);
    }
    return parts;
}

int run_allocate(int argc, char* argv[]) {
    if (argc < 5) {
        std::cout << "{\"ok\":false,\"error\":\"Invalid allocate arguments\"}\n";
        return 1;
    }

    std::string wheel_type = argv[2];
    int wants_ev = std::atoi(argv[3]);
    int allow_fallback = std::atoi(argv[4]);

    std::vector<Slot> slots;
    for (int i = 5; i < argc; ++i) {
        auto parts = split(argv[i], ',');
        if (parts.size() < 7) continue;
        Slot s;
        s.slot_id = parts[0];
        s.lane = parts[1];
        s.wheel_type = parts[2];
        s.is_ev_charger = std::atoi(parts[3].c_str());
        s.distance_rank = std::atoi(parts[4].c_str());
        s.status = parts[5];
        s.sensor_occupied = std::atoi(parts[6].c_str());
        slots.push_back(s);
    }

    auto sort_by_rank = [](const Slot& a, const Slot& b) {
        if (a.distance_rank != b.distance_rank) return a.distance_rank < b.distance_rank;
        if (a.lane != b.lane) return a.lane < b.lane;
        return a.slot_id < b.slot_id;
    };

    std::vector<Slot> exact_matches;
    std::vector<Slot> non_ev_fallbacks;

    for (const auto& s : slots) {
        if (s.wheel_type != wheel_type) continue;
        if (s.status != "AVAILABLE" || s.sensor_occupied != 0) continue;

        if (wants_ev == 1) {
            if (s.is_ev_charger == 1) {
                exact_matches.push_back(s);
            } else {
                non_ev_fallbacks.push_back(s);
            }
        } else {
            // Non-EV driver prefers non-EV slots first so EV bays stay free for EV drivers,
            // but if non-EV bays are full, allow an EV bay without charging fee.
            if (s.is_ev_charger == 0) {
                exact_matches.push_back(s);
            } else {
                non_ev_fallbacks.push_back(s);
            }
        }
    }

    std::sort(exact_matches.begin(), exact_matches.end(), sort_by_rank);
    std::sort(non_ev_fallbacks.begin(), non_ev_fallbacks.end(), sort_by_rank);

    if (!exact_matches.empty()) {
        const auto& chosen = exact_matches.front();
        std::cout << "{\"ok\":true,\"status\":\"ALLOCATED\",\"slot_id\":\"" << chosen.slot_id
                  << "\",\"distance_rank\":" << chosen.distance_rank
                  << ",\"fallback_used\":false}\n";
        return 0;
    }

    if (wants_ev == 1 && !non_ev_fallbacks.empty()) {
        const auto& candidate = non_ev_fallbacks.front();
        if (allow_fallback == 1) {
            std::cout << "{\"ok\":true,\"status\":\"ALLOCATED\",\"slot_id\":\"" << candidate.slot_id
                      << "\",\"distance_rank\":" << candidate.distance_rank
                      << ",\"fallback_used\":true}\n";
        } else {
            std::cout << "{\"ok\":true,\"status\":\"EV_FALLBACK_OFFER\",\"candidate_slot_id\":\""
                      << candidate.slot_id << "\",\"distance_rank\":" << candidate.distance_rank
                      << "}\n";
        }
        return 0;
    }

    if (wants_ev == 0 && !non_ev_fallbacks.empty()) {
        const auto& chosen = non_ev_fallbacks.front();
        std::cout << "{\"ok\":true,\"status\":\"ALLOCATED\",\"slot_id\":\"" << chosen.slot_id
                  << "\",\"distance_rank\":" << chosen.distance_rank
                  << ",\"fallback_used\":true}\n";
        return 0;
    }

    std::cout << "{\"ok\":false,\"status\":\"FULL\"}\n";
    return 0;
}

int run_bill(int argc, char* argv[]) {
    if (argc < 12) {
        std::cout << "{\"ok\":false,\"error\":\"Invalid bill arguments\"}\n";
        return 1;
    }

    std::string wheel_type = argv[2];
    int duration_minutes = std::max(0, std::atoi(argv[3]));
    int grace_minutes = std::max(0, std::atoi(argv[4]));
    double rate_2w = std::atof(argv[5]);
    double rate_4w = std::atof(argv[6]);
    double peak_multiplier = std::atof(argv[7]);
    int is_peak = std::atoi(argv[8]);
    int is_ev_slot = std::atoi(argv[9]);
    double energy_kwh = std::max(0.0, std::atof(argv[10]));
    double ev_rate = std::max(0.0, std::atof(argv[11]));

    int billable_minutes = std::max(0, duration_minutes - grace_minutes);
    double hourly_rate = (wheel_type == "2W") ? rate_2w : rate_4w;
    double applied_multiplier = (is_peak == 1) ? peak_multiplier : 1.0;

    double parking_fee = round2((static_cast<double>(billable_minutes) / 60.0) * hourly_rate * applied_multiplier);
    double ev_fee = (is_ev_slot == 1 && energy_kwh > 0.0) ? round2(energy_kwh * ev_rate) : 0.0;
    double total_amount = round2(parking_fee + ev_fee);

    std::cout << std::fixed << std::setprecision(2)
              << "{\"ok\":true"
              << ",\"duration_minutes\":" << duration_minutes
              << ",\"grace_minutes\":" << grace_minutes
              << ",\"billable_minutes\":" << billable_minutes
              << ",\"hourly_rate\":" << hourly_rate
              << ",\"applied_multiplier\":" << applied_multiplier
              << ",\"parking_fee\":" << parking_fee
              << ",\"ev_kwh\":" << (is_ev_slot == 1 ? energy_kwh : 0.0)
              << ",\"ev_rate\":" << ev_rate
              << ",\"ev_fee\":" << ev_fee
              << ",\"total_amount\":" << total_amount
              << "}\n";
    return 0;
}

}  // namespace

int main(int argc, char* argv[]) {
    if (argc < 2) {
        std::cout << "{\"ok\":false,\"error\":\"Missing mode\"}\n";
        return 1;
    }

    std::string mode = argv[1];
    if (mode == "allocate") {
        return run_allocate(argc, argv);
    }
    if (mode == "bill") {
        return run_bill(argc, argv);
    }

    std::cout << "{\"ok\":false,\"error\":\"Unknown mode\"}\n";
    return 1;
}
