#include "live_dialogue.hpp"
#include <cassert>
#include <iostream>
using J = nlohmann::json;

int main() {
    LiveDialogue d;
    auto snapshot=[&]{return d.snapshot("12.1","");};
    auto start=[&](std::string role,std::string id,J parts){
        d.feed({{"v",{{"message",{{"author",{{"role",role}}},{"id",id},
            {"content",{{"content_type","multimodal_text"},{"parts",parts}}}}}}}});
    };
    auto part=[](std::string text){return J{{"content_type","audio_transcription"},{"text",text}};};
    auto add=[](std::string text){return J{{"o","append"},{"p","/message/content/parts/0/text"},{"v",text}};};
    d.feed(add("before a message"));
    assert(snapshot()["messages"].empty());
    start("user","cloud-id-1",J::array({part("Привет")}));
    d.feed({{"v",J::array({add("!"),{{"o","append"},{"p","/message/metadata/debug"},{"v","hidden"}}})}});
    assert(snapshot()["messages"][0]["text"]=="Привет!");
    auto cursor=snapshot()["cursor"].get<std::string>();
    assert(!d.snapshot("12.1",cursor).contains("messages"));
    assert(d.snapshot("12.2",cursor).contains("messages"));
    start("assistant","cloud-id-2",J::array());
    d.feed(add("От"));
    d.feed({{"v","вет"}});
    assert(snapshot()["messages"][1]["text"]=="Ответ");
    d.feed({{"o","replace"},{"p","/message/content/parts/0/text"},{"v","Новый ответ"}});
    assert(snapshot()["messages"][1]["text"]=="Новый ответ");
    start("user","cloud-id-1",J::array({part("Исправление"),{{"content_type","audio_asset_pointer"},{"text","private"}}}));
    assert(snapshot()["messages"].size()==2);
    assert(snapshot()["messages"][0]["text"]=="Исправление");
    assert(snapshot().dump().find("cloud-id")==std::string::npos);
    start("tool","bad",J::array({"hidden"}));d.feed(add("hidden"));
    d.feed(J::parse(R"({"v":{"message":{"id":"b","author":{"role":"assistant"},"content":{"content_type":"thoughts","parts":["hidden"]}}}})"));
    d.feed(add("hidden"));
    d.feed(J::parse(R"({"v":{"message":{"id":"c","author":{"role":"user"},"metadata":{"is_visually_hidden_from_conversation":true},"content":{"content_type":"text","parts":["hidden"]}}}})"));
    d.feed(add("hidden"));
    d.feed({{"v",{{"message",nullptr}}}});
    d.feed(add("hidden"));
    assert(snapshot().dump().find("hidden")==std::string::npos);
    assert(snapshot()["messages"].size()==2);
    for (int i=0;i<32;++i) start("user",std::to_string(i),J::array({part("ok")}));
    d.feed(add(std::string(4093,'x')+"я"));
    assert(snapshot()["messages"].size()==24);
    assert(snapshot()["messages"].back()["clipped"]==true);
    assert(snapshot()["messages"].back()["text"].get<std::string>().size()==4095);
    assert(J::parse(snapshot().dump())==snapshot());
    LiveDialogue next;
    assert(next.snapshot("12.2",cursor)["messages"].empty());
    std::cout<<"PASS dialogue roles, updates, hidden content, UTF-8 limits and session boundary\n";
}
