#pragma once
#include <nlohmann/json.hpp>
#include <algorithm>
#include <deque>
#include <map>
#include <mutex>
#include <string>

// One instance per VoiceCall. Never include these strings in status, stats or logs.
class LiveDialogue {
    using J = nlohmann::json;
    struct Line {
        std::string id, role;
        unsigned number;
        std::map<unsigned,std::string> parts;
        bool clipped = false;
    };
    std::mutex mutex;
    std::deque<Line> lines;
    unsigned current = 0, serial = 0, revision = 0;
    int continuation = -1;
    static constexpr unsigned limit = 4096;

    static std::string field(const J &obj, const char *name) {
        auto it = obj.find(name);
        return it != obj.end() && it->is_string() ? it->get<std::string>() : "";
    }
    static bool visible(const J &msg) {
        auto role = field(msg.at("author"), "role");
        auto channel = field(msg, "channel"), recipient = field(msg, "recipient");
        auto type = field(msg.at("content"), "content_type");
        return (role == "user" || role == "assistant") &&
            (channel.empty() || channel == "final" || channel == "commentary") &&
            (recipient.empty() || recipient == "all") &&
            (type == "multimodal_text" || type == "text") &&
            !(msg.contains("metadata") && msg["metadata"].is_object() &&
              msg["metadata"].value("is_visually_hidden_from_conversation", false));
    }
    static std::string text(const J &part) {
        if (part.is_string()) return part.get<std::string>();
        return field(part, "content_type") == "audio_transcription" ? field(part, "text") : "";
    }
    void put(Line &line, unsigned index, const std::string &value, bool append) {
        if (index >= 32) return;
        auto &slot = line.parts[index];
        size_t used = 0;
        for (auto &p : line.parts) used += p.second.size();
        if (!append) used -= slot.size();
        auto n = std::min(value.size(), limit - used);
        if (n < value.size()) {
            while (n && (static_cast<unsigned char>(value[n]) & 0xc0) == 0x80) --n;
            line.clipped = true;
        }
        if (!append) slot.clear();
        slot.append(value, 0, n);
        ++revision;
    }
    void begin(const J &msg) {
        current = 0;
        continuation = -1;
        const auto id = field(msg, "id");
        if (id.empty() || id.size() > 128 || !visible(msg)) return;
        const auto role = field(msg["author"], "role");
        auto it = std::find_if(lines.begin(), lines.end(), [&](const Line &l) {return l.id == id;});
        if (it == lines.end()) {
            if (lines.size() == 24) lines.pop_front();
            lines.push_back({id,role,++serial,{}});
            it = std::prev(lines.end());
        }
        if (it->role != role) return;
        current = it->number;
        const auto &content = msg["content"];
        if (content.contains("parts") && content["parts"].is_array()) {
            it->parts.clear();
            it->clipped = false;
            ++revision;
            unsigned index = 0;
            for (auto &part : content["parts"]) {
                if (index >= 32) break;
                put(*it, index++, text(part), false);
            }
        }
    }
    void patch(Line &line, const J &op) {
        const auto path = field(op,"p"), action = field(op,"o");
        if (!op.contains("v")) return;
        const auto &v = op["v"];
        if (path.empty() && action.empty() && continuation >= 0 && v.is_string()) {
            put(line, continuation, v.get<std::string>(), true);
            return;
        }
        continuation = -1;
        if (action != "append" && action != "replace" && action != "add") return;
        if (path == "/message/content/parts" && action == "append" && v.is_array()) {
            unsigned index = line.parts.empty() ? 0 : line.parts.rbegin()->first + 1;
            for (auto &part : v) {
                if (index >= 32) break;
                put(line,index++,text(part),false);
            }
            return;
        }
        static const std::string base = "/message/content/parts/";
        if (path.compare(0,base.size(),base) != 0) return;
        auto tail = path.substr(base.size());
        auto slash = tail.find('/');
        if (slash != std::string::npos && tail.substr(slash) != "/text") return;
        auto number = tail.substr(0,slash);
        if (number.empty() || number.size() > 2 || number.find_first_not_of("0123456789") != std::string::npos) return;
        unsigned index = std::stoul(number);
        if (index >= 32) return;
        if (action == "append" && v.is_string()) continuation = static_cast<int>(index);
        put(line,index,text(v),action == "append");
    }
public:
    void feed(const J &delta) noexcept {
        std::lock_guard<std::mutex> lock(mutex);
        try {
            if (!delta.is_object() || !delta.contains("v")) return;
            const auto &v = delta["v"];
            if (v.is_object() && v.contains("message")) {begin(v["message"]);return;}
            if (!current) return;
            for (auto &line : lines) if (line.number == current) {
                if (v.is_array() && (field(delta,"p").empty() || field(delta,"o") == "patch")) {
                    for (auto &op : v) patch(line,op);
                } else patch(line,delta);
                break;
            }
        } catch (...) {current = 0;continuation = -1;}
    }
    J snapshot(const std::string &session, const std::string &after) {
        std::lock_guard<std::mutex> lock(mutex);
        const auto cursor = session + "." + std::to_string(revision);
        J out = {{"phase","active"},{"session",session},{"cursor",cursor}};
        if (after == cursor) return out;
        auto &rows = out["messages"] = J::array();
        for (auto &line : lines) {
            std::string body;
            for (auto &p : line.parts) body += p.second;
            if (!body.empty()) rows.push_back({{"id",line.number},{"role",line.role},
                {"text",body},{"clipped",line.clipped}});
        }
        return out;
    }
};
