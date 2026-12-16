#include "../utils/TestUtils.h"
#include "Global.h"
#include "luaInclude.h"
#include "helpers/DestroyObject.h"
#include "../utils/heap/HeapCounter.h"

#include <algorithm>
#include <functional>
#include <map>
#include <new>
#include <string>
#include <vector>

/**
 * Test: Heap growth
 *
 * For each game class Hyperspace allocates with new, builds an object the way Hyperspace
 * does and destroys it many times, once per way of destroying it:
 *   delete             what Hyperspace does today, runs only the header's C++ destructor
 *   destructor + free  the game's own destructor (D1/D2), then the block is freed
 *
 * Each stage compares the bytes in use on the heap before and after the loop. A way of
 * destroying that grows the heap leaks what the object owned, even though the block itself
 * was freed.
 */

// Early log mark
static const int EARLY_MARK = 10;

// Late log mark (EARLY_MARK, LAST_MARK]
static const int LAST_MARK = 100;

// collects lua garbage to make tests more percise
static void collect_lua_garbage()
{
    lua_State* lua = G_->getLuaContext()->GetLua();

    lua_gc(lua, LUA_GCCOLLECT, 0);

    lua_gc(lua, LUA_GCCOLLECT, 0);
}

// max amount of median growth to pass a test
static const long long MEDIAN_GROWTH_THRESHOLD = 10;

// max amount of max growth to pass a test
static const long long MAX_GROWTH_THRESHOLD = 200;

// One class and one way of destroying it
struct HeapGrowthCase
{
    std::string name;
    std::function<void*()> create;
    std::function<void(void*)> destroy;
};


static const char* PLAYER_SHIP_BLUEPRINTS[] = {
    "PLAYER_SHIP_HARD", "PLAYER_SHIP_HARD_2", "PLAYER_SHIP_HARD_3",
    "PLAYER_SHIP_CIRCLE", "PLAYER_SHIP_CIRCLE_2", "PLAYER_SHIP_CIRCLE_3",
    "PLAYER_SHIP_FED", "PLAYER_SHIP_FED_2", "PLAYER_SHIP_FED_3",
    "PLAYER_SHIP_ENERGY", "PLAYER_SHIP_ENERGY_2", "PLAYER_SHIP_ENERGY_3",
    "PLAYER_SHIP_MANTIS", "PLAYER_SHIP_MANTIS_2", "PLAYER_SHIP_MANTIS_3",
    "PLAYER_SHIP_JELLY", "PLAYER_SHIP_JELLY_2", "PLAYER_SHIP_JELLY_3",
    "PLAYER_SHIP_ROCK", "PLAYER_SHIP_ROCK_2", "PLAYER_SHIP_ROCK_3",
    "PLAYER_SHIP_STEALTH", "PLAYER_SHIP_STEALTH_2", "PLAYER_SHIP_STEALTH_3",
    "PLAYER_SHIP_CRYSTAL", "PLAYER_SHIP_CRYSTAL_2",
    "PLAYER_SHIP_ANAEROBIC", "PLAYER_SHIP_ANAEROBIC_2",
};

// A player ship built once for the whole test
static ShipManager* create_player_ship(const char* blueprintName)
{
    static std::map<std::string, ShipManager*> ships;

    auto found = ships.find(blueprintName);
    if (found != ships.end())
    {
        return found->second;
    }

    ShipBlueprint* blueprint = G_->GetBlueprints()->GetShipBlueprint(blueprintName, -1);

    ShipManager* ship = new ShipManager(0);
    ship->OnInit(blueprint, 0);

    ships[blueprintName] = ship;

    return ship;
}

// The first player ship that has the system installed
static ShipManager* ship_with_system(int systemId)
{
    for (const char* blueprintName : PLAYER_SHIP_BLUEPRINTS)
    {
        ShipManager* ship = create_player_ship(blueprintName);

        if (ship->HasSystem(systemId))
        {
            return ship;
        }
    }

    return nullptr;
}

static ShipManager* kestrel()
{
    return create_player_ship("PLAYER_SHIP_HARD");
}

// Game has a vector of livingNames that in real game clears
// We should clear it manually in this test to simulare real behavior
// Else heap would grow with this vector being populated by new crew names created by new CrewMember
static void reset_used_crew_names()
{
    std::vector<std::string> livingNames;

    for (CrewMember* crew : G_->GetCrewFactory()->crewMembers)
    {
        std::string longName = crew->GetLongName();

        livingNames.push_back(longName);
    }

    G_->GetBlueprints()->currentNames = livingNames;
}

// Defines a function to create and to destroy each game object used by hs
static std::vector<HeapGrowthCase> build_heap_growth_cases()
{
    std::vector<HeapGrowthCase> cases;

    // Plain UI objects
    cases.push_back({"Button",
        []() -> void* { return new Button(); },
        [](void* object) { destroy_object(static_cast<Button*>(object)); }});

    cases.push_back({"TextButton",
        []() -> void* { return new TextButton(); },
        [](void* object) { destroy_object(static_cast<TextButton*>(object)); }});

    cases.push_back({"WarningMessage",
        []() -> void* { return new WarningMessage(); },
        [](void* object) { destroy_object(static_cast<WarningMessage*>(object)); }});

    cases.push_back({"ConfirmWindow",
        []() -> void* { return new ConfirmWindow(); },
        [](void* object) { destroy_object(static_cast<ConfirmWindow*>(object)); }});

    cases.push_back({"InfoBox",
        []() -> void* { return new InfoBox(); },
        [](void* object) { destroy_object(static_cast<InfoBox*>(object)); }});

    cases.push_back({"WindowFrame",
        []() -> void* { return new WindowFrame(0, 0, 410, 200); },
        [](void* object) { destroy_object(static_cast<WindowFrame*>(object)); }});

    cases.push_back({"CachedImage",
        []() -> void* { return new CachedImage("people/human_base.png", 0, 0); },
        [](void* object) { destroy_object(static_cast<CachedImage*>(object)); }});

    cases.push_back({"CAchievement",
        []() -> void* { return new CAchievement(); },
        [](void* object) { destroy_object(static_cast<CAchievement*>(object)); }});

    cases.push_back({"ShipButton",
        []() -> void* { return new ShipButton(0, 0); },
        [](void* object) { destroy_object(static_cast<ShipButton*>(object)); }});

    cases.push_back({"FocusWindow",
        []() -> void* { return new FocusWindow(); },
        [](void* object) { destroy_object(static_cast<FocusWindow*>(object)); }});

    cases.push_back({"TextInput",
        []() -> void* { return new TextInput(10, TextInput::AllowedCharType::ALLOW_ANY, ""); },
        [](void* object) { destroy_object(static_cast<TextInput*>(object)); }});

    cases.push_back({"TimerHelper",
        []() -> void* { return new TimerHelper(false); },
        [](void* object) { destroy_object(static_cast<TimerHelper*>(object)); }});

    // Messages and animations
    cases.push_back({"DamageMessage",
        []() -> void* {
            return new DamageMessage(1.f, Pointf(0, 0), DamageMessage::MISS);
        },
        [](void* object) { destroy_object(static_cast<DamageMessage*>(object)); }});

    cases.push_back({"Animation",
        []() -> void* {
            return new Animation(G_->GetAnimationControl()->GetAnimation("fire_small"));
        },
        [](void* object) { destroy_object(static_cast<Animation*>(object)); }});

    cases.push_back({"CrewAnimation",
        []() -> void* { return new CrewAnimation(0, "human", Pointf(0, 0), false); },
        [](void* object) { destroy_object(static_cast<CrewAnimation*>(object)); }});

    cases.push_back({"RepairAnimation",
        []() -> void* { return new RepairAnimation(0, "human", Pointf(0, 0), false); },
        [](void* object) { destroy_object(static_cast<RepairAnimation*>(object)); }});

    cases.push_back({"RockAnimation",
        []() -> void* { return new RockAnimation("rock", 0, Pointf(0, 0), false); },
        [](void* object) { destroy_object(static_cast<RockAnimation*>(object)); }});

    cases.push_back({"MantisAnimation",
        []() -> void* {
            MantisAnimation* animation = new MantisAnimation;
            animation->constructor(0, "mantis", Pointf(0, 0), false);
            return animation;
        },
        [](void* object) { destroy_object(static_cast<MantisAnimation*>(object)); }});

    // World objects
    cases.push_back({"Store",
        []() -> void* { return new Store(); },
        [](void* object) { destroy_object(static_cast<Store*>(object)); }});

    cases.push_back({"LocationEvent",
        []() -> void* { return new LocationEvent(); },
        [](void* object) { destroy_object(static_cast<LocationEvent*>(object)); }});

    cases.push_back({"Location",
        []() -> void* { return new Location(); },
        [](void* object) { destroy_object(static_cast<Location*>(object)); }});

    cases.push_back({"Sector",
        []() -> void* { return new Sector(); },
        [](void* object) { destroy_object(static_cast<Sector*>(object)); }});

    // Projectiles
    cases.push_back({"LaserBlast",
        []() -> void* { return new LaserBlast(Pointf(0, 0), 0, 1, Pointf(10, 10)); },
        [](void* object) { destroy_object(static_cast<LaserBlast*>(object)); }});

    cases.push_back({"BombProjectile",
        []() -> void* { return new BombProjectile(Pointf(0, 0), 0, 1, Pointf(10, 10)); },
        [](void* object) { destroy_object(static_cast<BombProjectile*>(object)); }});

    cases.push_back({"Missile",
        []() -> void* { return new Missile(Pointf(0, 0), 0, 1, Pointf(10, 10), 0.f); },
        [](void* object) { destroy_object(static_cast<Missile*>(object)); }});

    cases.push_back({"Asteroid",
        []() -> void* { return new Asteroid(Pointf(0, 0), 0); },
        [](void* object) { destroy_object(static_cast<Asteroid*>(object)); }});

    cases.push_back({"PDSFire",
        []() -> void* { return new PDSFire(Point(0, 0), 0, Pointf(10, 10)); },
        [](void* object) { destroy_object(static_cast<PDSFire*>(object)); }});

    cases.push_back({"BeamWeapon",
        []() -> void* {
            return new BeamWeapon(Pointf(0, 0), 0, 1, Pointf(10, 10), Pointf(20, 20), 50, &kestrel()->_targetable);
        },
        [](void* object) { destroy_object(static_cast<BeamWeapon*>(object)); }});

    // Drones and crew
    cases.push_back({"CombatDrone",
        []() -> void* {
            return new CombatDrone(0, 0, G_->GetBlueprints()->GetDroneBlueprint("COMBAT_1"));
        },
        [](void* object) { destroy_object(static_cast<CombatDrone*>(object)); }});

    cases.push_back({"BoarderPodDrone",
        []() -> void* {
            return new BoarderPodDrone(0, 0, *G_->GetBlueprints()->GetDroneBlueprint("BOARDER"));
        },
        [](void* object) { destroy_object(static_cast<BoarderPodDrone*>(object)); }});

    cases.push_back({"CrewMember",
        []() -> void* {
            CrewAnimation* animation = new CrewAnimation(0, "human", Pointf(0, 0), false);
            CrewBlueprint blueprint = G_->GetBlueprints()->GetCrewBlueprint("human");
            return new CrewMember(blueprint, 0, false, animation);
        },
        [](void* object) { destroy_object(static_cast<CrewMember*>(object)); }});

    // Systems
    cases.push_back({"OxygenSystem",
        []() -> void* { return new OxygenSystem(4, -1, 0, 0); },
        [](void* object) { destroy_object(static_cast<OxygenSystem*>(object)); }});

    cases.push_back({"Shields",
        []() -> void* { return new Shields(0, 0, 0, kestrel()->myBlueprint.shieldFile); },
        [](void* object) { destroy_object(static_cast<Shields*>(object)); }});

    // System boxes
    cases.push_back({"SystemBox",
        []() -> void* { return new SystemBox(Point(0, 269), kestrel()->GetSystem(0), true); },
        [](void* object) { destroy_object(static_cast<SystemBox*>(object)); }});

    cases.push_back({"DoorBox",
        []() -> void* { return new DoorBox(Point(0, 0), kestrel()->GetSystem(8), kestrel()); },
        [](void* object) { destroy_object(static_cast<DoorBox*>(object)); }});

    cases.push_back({"WeaponSystemBox",
        []() -> void* {
            return new WeaponSystemBox(Point(0, 0), kestrel()->GetSystem(3), &G_->GetCApp()->gui->combatControl.weapControl);
        },
        [](void* object) { destroy_object(static_cast<WeaponSystemBox*>(object)); }});

    cases.push_back({"SystemCustomBox",
        []() -> void* { return new SystemCustomBox(Point(0, 425), kestrel()->GetSystem(0), kestrel()); },
        [](void* object) { destroy_object(static_cast<SystemCustomBox*>(object)); }});

    // delete crashes: ~UpgradeBox() calls the game destructor, then the members are destroyed again
    cases.push_back({"UpgradeBox",
        []() -> void* { return new UpgradeBox(kestrel(), kestrel()->GetSystem(0), Point(0, 0), false); },
        [](void* object) { destroy_object(static_cast<UpgradeBox*>(object)); }});

    cases.push_back({"TeleportBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(9);
            return new TeleportBox(Point(0, 0), ship->teleportSystem);
        },
        [](void* object) { destroy_object(static_cast<TeleportBox*>(object)); }});

    cases.push_back({"CloakingBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(10);
            return new CloakingBox(Point(0, 0), ship->cloakSystem);
        },
        [](void* object) { destroy_object(static_cast<CloakingBox*>(object)); }});

    cases.push_back({"ArtilleryBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(11);
            return new ArtilleryBox(Point(0, 0), ship->artillerySystems[0]);
        },
        [](void* object) { destroy_object(static_cast<ArtilleryBox*>(object)); }});

    cases.push_back({"BatteryBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(12);
            return new BatteryBox(Point(0, 0), ship->batterySystem);
        },
        [](void* object) { destroy_object(static_cast<BatteryBox*>(object)); }});

    cases.push_back({"CloneBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(13);
            return new CloneBox(Point(0, 0), ship->cloneSystem);
        },
        [](void* object) { destroy_object(static_cast<CloneBox*>(object)); }});

    cases.push_back({"MindBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(14);
            return new MindBox(Point(0, 0), ship->mindSystem);
        },
        [](void* object) { destroy_object(static_cast<MindBox*>(object)); }});

    cases.push_back({"HackBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(15);
            return new HackBox(Point(0, 0), ship->hackingSystem, ship);
        },
        [](void* object) { destroy_object(static_cast<HackBox*>(object)); }});

    // Equipment boxes
    cases.push_back({"EquipmentBox",
        []() -> void* { return new EquipmentBox(Point(0, 0), 0); },
        [](void* object) { destroy_object(static_cast<EquipmentBox*>(object)); }});

    cases.push_back({"WeaponEquipBox",
        []() -> void* { return new WeaponEquipBox(Point(0, 0), kestrel()->weaponSystem, 0); },
        [](void* object) { destroy_object(static_cast<WeaponEquipBox*>(object)); }});

    cases.push_back({"DroneEquipBox",
        []() -> void* {
            ShipManager* ship = ship_with_system(4);
            return new DroneEquipBox(Point(0, 0), ship->droneSystem, 0);
        },
        [](void* object) { destroy_object(static_cast<DroneEquipBox*>(object)); }});

    cases.push_back({"AugmentEquipBox",
        []() -> void* { return new AugmentEquipBox(Point(0, 0), kestrel(), 0); },
        [](void* object) { destroy_object(static_cast<AugmentEquipBox*>(object)); }});

    cases.push_back({"CrewEquipBox",
        []() -> void* { return new CrewEquipBox(Point(0, 0), kestrel(), 0); },
        [](void* object) { destroy_object(static_cast<CrewEquipBox*>(object)); }});

    cases.push_back({"CrewCustomizeBox",
        []() -> void* {
            return new CrewCustomizeBox(Point(0, 0), kestrel(), 0);
        },
        [](void* object) { destroy_object(static_cast<CrewCustomizeBox*>(object)); }});

    // Store boxes
    cases.push_back({"StoreBox",
        []() -> void* { return new StoreBox("storeUI/store_weapons", nullptr, nullptr); },
        [](void* object) { destroy_object(static_cast<StoreBox*>(object)); }});

    cases.push_back({"ItemStoreBox",
        []() -> void* { return new ItemStoreBox(kestrel(), "fuel"); },
        [](void* object) { destroy_object(static_cast<ItemStoreBox*>(object)); }});

    cases.push_back({"RepairStoreBox",
        []() -> void* { return new RepairStoreBox(kestrel(), false, 2); },
        [](void* object) { destroy_object(static_cast<RepairStoreBox*>(object)); }});

    cases.push_back({"CrewStoreBox",
        []() -> void* { return new CrewStoreBox(kestrel(), 1, "human"); },
        [](void* object) { destroy_object(static_cast<CrewStoreBox*>(object)); }});

    cases.push_back({"AugmentStoreBox",
        []() -> void* {
            return new AugmentStoreBox(kestrel(), G_->GetBlueprints()->GetAugmentBlueprint("SCRAP_COLLECTOR"));
        },
        [](void* object) { destroy_object(static_cast<AugmentStoreBox*>(object)); }});

    cases.push_back({"WeaponStoreBox",
        []() -> void* {
            return new WeaponStoreBox(kestrel(), nullptr, G_->GetBlueprints()->GetWeaponBlueprint("LASER_BURST_1"));
        },
        [](void* object) { destroy_object(static_cast<WeaponStoreBox*>(object)); }});

    cases.push_back({"DroneStoreBox",
        []() -> void* {
            return new DroneStoreBox(kestrel(), nullptr, G_->GetBlueprints()->GetDroneBlueprint("COMBAT_1"));
        },
        [](void* object) { destroy_object(static_cast<DroneStoreBox*>(object)); }});

    cases.push_back({"SystemStoreBox",
        []() -> void* { return new SystemStoreBox(kestrel(), nullptr, 10); },
        [](void* object) { destroy_object(static_cast<SystemStoreBox*>(object)); }});

    return cases;
}

// Heap bytes in use after Lua frees its garbage
static long long heap_bytes_after_cleanup()
{
    collect_lua_garbage();

    return counted_heap_bytes();
}

// Creates and destroys the object count times, recording heap growth after each
static void measure_object_growths(const HeapGrowthCase& entry, int count, long long& bytesBefore, std::vector<long long>& growths)
{
    for (int i = 0; i < count; ++i)
    {
        void* object = entry.create();

        entry.destroy(object);

        reset_used_crew_names();

        long long bytesAfter = heap_bytes_after_cleanup();

        growths.push_back(bytesAfter - bytesBefore);

        bytesBefore = bytesAfter;
    }
}

// Middle value of the growths
static long long median_growth(std::vector<long long> growths)
{
    std::sort(growths.begin(), growths.end());

    size_t middle = growths.size() / 2;

    if (growths.size() % 2 == 1) return growths[middle];

    return (growths[middle - 1] + growths[middle]) / 2;
}

// Used for log. Min, max and median growth as one line for the log
static std::string growth_summary(const std::vector<long long>& growths)
{
    long long smallest = *std::min_element(growths.begin(), growths.end());

    long long largest = *std::max_element(growths.begin(), growths.end());

    long long median = median_growth(growths);

    return "min " + std::to_string(smallest) + ", max " + std::to_string(largest) + ", median " + std::to_string(median);
}

static void RunHeapGrowthTest(TestFramework::Test& test, TestFramework::TestStages& stages)
{
    test.section("Heap Growth Test");

    for (const HeapGrowthCase& entry : build_heap_growth_cases())
    {
        stages.addStage(entry.name, [&test, entry]() {
            std::vector<long long> earlyGrowths;
            std::vector<long long> lateGrowths;

            int earlyCount = EARLY_MARK - 1;
            int lateCount = LAST_MARK - EARLY_MARK;

            earlyGrowths.reserve(earlyCount);
            lateGrowths.reserve(lateCount);

            start_heap_counting();

            long long bytesAtStart = heap_bytes_after_cleanup();

            void* firstObject = entry.create();

            entry.destroy(firstObject);

            reset_used_crew_names();

            long long bytesBefore = heap_bytes_after_cleanup();

            long long firstGrowth = bytesBefore - bytesAtStart;

            measure_object_growths(entry, earlyCount, bytesBefore, earlyGrowths);

            measure_object_growths(entry, lateCount, bytesBefore, lateGrowths);

            stop_heap_counting();

            std::string earlyRange = "2-" + std::to_string(EARLY_MARK);
            std::string lateRange = std::to_string(EARLY_MARK + 1) + "-" + std::to_string(LAST_MARK);

            test.log(entry.name + ": heap growth 0-1: " + std::to_string(firstGrowth) + " bytes");

            test.log(entry.name + ": heap growth " + earlyRange + ": " + growth_summary(earlyGrowths));

            test.log(entry.name + ": heap growth " + lateRange + ": " + growth_summary(lateGrowths));

            long long threshold = MEDIAN_GROWTH_THRESHOLD;

            long long lateMedian = median_growth(lateGrowths);

            bool withinThreshold = lateMedian <= threshold;
            int growthOverThreshold = withinThreshold ? 0 : (int)lateMedian;

            std::string assertName = lateRange
                + " Median heap growth (threshold " + std::to_string(threshold) + ")";

            test.assertEquals(0, growthOverThreshold, assertName);

            long long lateMax = *std::max_element(lateGrowths.begin(), lateGrowths.end());

            bool maxWithinThreshold = lateMax <= MAX_GROWTH_THRESHOLD;
            int maxOverThreshold = maxWithinThreshold ? 0 : (int)lateMax;

            std::string maxAssertName = lateRange
                + " Max heap growth (threshold " + std::to_string(MAX_GROWTH_THRESHOLD) + ")";

            test.assertEquals(0, maxOverThreshold, maxAssertName);
        });
    }
}

// Auto-register
static TestFramework::TestRegistrar _heapGrowthTest("HeapGrowth", RunHeapGrowthTest, "MainMenu");
