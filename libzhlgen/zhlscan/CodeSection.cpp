// Each branch mirrors the matching SigScan::Init(): Mach-O scans __TEXT,__text,
// PE scans .text for its full VirtualSize, Linux scans the whole first
// executable PT_LOAD segment. Memory beyond the file-backed bytes is zero,
// as the loader leaves it.

#include "CodeSection.h"

#include <LIEF/ELF.hpp>
#include <LIEF/MachO.hpp>
#include <LIEF/PE.hpp>

namespace {

void CopyMapped(LIEF::span<const uint8_t> content, uint64_t mappedSize, std::vector<unsigned char>& code)
{
    code.assign(content.begin(), content.end());
    code.resize(mappedSize, 0);
}

struct Piece
{
    uint64_t va;
    uint64_t size;
    LIEF::span<const uint8_t> content;
};

void BuildImage(const std::vector<Piece>& pieces, std::vector<unsigned char>& image, uint64_t& imageVa)
{
    uint64_t begin = UINT64_MAX, end = 0;
    for (const Piece& piece : pieces)
    {
        begin = std::min(begin, piece.va);
        end = std::max(end, piece.va + piece.size);
    }
    image.clear();
    imageVa = 0;
    if (begin >= end)
    {
        return;
    }
    imageVa = begin;
    image.assign(end - begin, 0);
    for (const Piece& piece : pieces)
    {
        std::copy(piece.content.begin(), piece.content.begin() + std::min<uint64_t>(piece.content.size(), piece.size), image.begin() + (piece.va - begin));
    }
}

bool ReadMachO(const std::string& path, std::vector<unsigned char>& code, uint64_t& codeVa,
               std::vector<unsigned char>& image, uint64_t& imageVa, std::string& error)
{
    std::unique_ptr<LIEF::MachO::FatBinary> fat = LIEF::MachO::Parser::parse(path);
    const LIEF::MachO::Binary* binary = fat ? fat->at(0) : nullptr;
    const LIEF::MachO::Section* text = binary ? binary->get_section("__TEXT", "__text") : nullptr;
    if (!text)
    {
        error = "no __TEXT,__text section";
        return false;
    }
    CopyMapped(text->content(), text->size(), code);
    codeVa = text->address();
    std::vector<Piece> pieces;
    for (const LIEF::MachO::SegmentCommand& segment : binary->segments())
    {
        if (segment.file_size() && segment.name() != "__LINKEDIT")
        {
            pieces.push_back({segment.virtual_address(), segment.virtual_size(), segment.content()});
        }
    }
    BuildImage(pieces, image, imageVa);
    return true;
}

bool ReadPE(const std::string& path, std::vector<unsigned char>& code, uint64_t& codeVa,
            std::vector<unsigned char>& image, uint64_t& imageVa, std::string& error)
{
    std::unique_ptr<LIEF::PE::Binary> binary = LIEF::PE::Parser::parse(path);
    const LIEF::PE::Section* text = binary ? binary->get_section(".text") : nullptr;
    if (!text)
    {
        error = "no .text section";
        return false;
    }
    CopyMapped(text->content(), text->virtual_size(), code);
    const uint64_t imageBase = binary->optional_header().imagebase();
    codeVa = imageBase + text->virtual_address();
    std::vector<Piece> pieces;
    for (const LIEF::PE::Section& section : binary->sections())
    {
        pieces.push_back({imageBase + section.virtual_address(), section.virtual_size(), section.content()});
    }
    BuildImage(pieces, image, imageVa);
    return true;
}

bool ReadElf(const std::string& path, std::vector<unsigned char>& code, uint64_t& codeVa,
             std::vector<unsigned char>& image, uint64_t& imageVa, std::string& error)
{
    std::unique_ptr<LIEF::ELF::Binary> binary = LIEF::ELF::Parser::parse(path);
    if (binary)
    {
        for (const LIEF::ELF::Segment& segment : binary->segments())
        {
            if (segment.type() == LIEF::ELF::Segment::TYPE::LOAD && segment.has(LIEF::ELF::Segment::FLAGS::X))
            {
                CopyMapped(segment.content(), segment.virtual_size(), code);
                codeVa = segment.virtual_address();
                std::vector<Piece> pieces;
                for (const LIEF::ELF::Segment& load : binary->segments())
                {
                    if (load.type() == LIEF::ELF::Segment::TYPE::LOAD)
                    {
                        pieces.push_back({load.virtual_address(), load.virtual_size(), load.content()});
                    }
                }
                BuildImage(pieces, image, imageVa);
                return true;
            }
        }
    }
    error = "no executable PT_LOAD segment";
    return false;
}

} // namespace

bool ReadCodeSection(const std::string& path, std::vector<unsigned char>& code, uint64_t& codeVa,
                     std::vector<unsigned char>& image, uint64_t& imageVa, std::string& error)
{
    if (LIEF::MachO::is_macho(path))
    {
        return ReadMachO(path, code, codeVa, image, imageVa, error);
    }
    if (LIEF::PE::is_pe(path))
    {
        return ReadPE(path, code, codeVa, image, imageVa, error);
    }
    if (LIEF::ELF::is_elf(path))
    {
        return ReadElf(path, code, codeVa, image, imageVa, error);
    }
    error = "not a Mach-O, PE or ELF binary";
    return false;
}
