#include "CooldownNumbers.h"
#include "CustomOptions.h"
#include "CustomWeapons.h"
#include <boost/algorithm/string.hpp>

HOOK_METHOD(WeaponBox, RenderBox, (bool dragging, bool flashPowerBox) -> void)
{
    LOG_HOOK("HOOK_METHOD -> WeaponBox::RenderBox -> Begin (CooldownNumbers.cpp)\n")
    super(dragging, flashPowerBox);
    if (pWeapon && CustomOptionsManager::GetInstance()->showWeaponCooldown.currentValue)
    {
        if (pWeapon->powered)
        {
            if (!pWeapon->targets.empty())
            {
                if (pWeapon->autoFiring)
                {
                    CSurface::GL_SetColor(GL_Color(255.f / 255.f, 255.f / 255.f, 50.f / 255.f, 1.f));
                }
                else
                {
                    CSurface::GL_SetColor(GL_Color(255.f / 255.f, 120.f / 255.f, 120.f / 255.f, 1.f));
                }
            }
            else
            {
                CSurface::GL_SetColor(GL_Color(243.f / 255.f, 255.f / 255.f, 230.f / 255.f, 1.f));
            }
        }
        else
        {
            CSurface::GL_SetColor(GL_Color(150.f / 255.f, 150.f / 255.f, 150.f / 255.f, 1.f));
        }
        std::stringstream stream;
        if (pWeapon->cooldown.first < 0 || pWeapon->cooldown.second < 0)
        {
            CSurface::GL_SetColor(GL_Color(150.f / 255.f, 150.f / 255.f, 150.f / 255.f, 1.f));
            stream << G_->GetTextLibrary()->GetText("weapon_cooldown_negative");
        }
        else
        {
            stream << std::fixed <<std::setprecision(1) << pWeapon->cooldown.first / (1 + pWeapon->GetAugmentationValue("AUTO_COOLDOWN")) << "/" << pWeapon->cooldown.second / (1 + pWeapon->GetAugmentationValue("AUTO_COOLDOWN"));
        }

        std::stringstream stream2;
        if (pWeapon->blueprint->boostPower.type == 2)
        {

            int boostLevel = std::min(pWeapon->boostLevel, pWeapon->blueprint->boostPower.count);
            int damage = pWeapon->blueprint->damage.iDamage;
            if (damage < 1)
            {
                damage = pWeapon->blueprint->damage.iIonDamage;
                if (damage < 1)
                {
                    damage = pWeapon->blueprint->damage.iPersDamage;
                    if (damage < 1)
                    {
                        damage = pWeapon->blueprint->damage.iSystemDamage;
                    }
                }
            }
            stream2 << std::setprecision(3) << damage + boostLevel * pWeapon->blueprint->boostPower.amount << " " + G_->GetTextLibrary()->GetText("damage_word");

        }
        std::string shotLimitString;
        auto weaponDef = CustomWeaponManager::instance->GetWeaponDefinition(pWeapon->blueprint->name);
        if (weaponDef->shotLimit >= 0)
        {
            int numShotsRemaining = weaponDef->shotLimit - pWeapon->shotsFiredAtTarget;
            shotLimitString = G_->GetTextLibrary()->GetText("shots_remaining");
            boost::algorithm::replace_all(shotLimitString, "\\1", std::to_string(numShotsRemaining));
        }

        std::string streamStr = stream.str();
        std::string stream2Str = stream2.str();

        auto context = Global::GetInstance()->getLuaContext();
        SWIG_NewPointerObj(context->GetLua(), pWeapon, context->getLibScript()->types.pProjectileFactory, 0);
        lua_pushnumber(context->GetLua(), pWeapon->cooldown.first / (1 + pWeapon->GetAugmentationValue("AUTO_COOLDOWN")));
        lua_pushnumber(context->GetLua(), pWeapon->cooldown.second / (1 + pWeapon->GetAugmentationValue("AUTO_COOLDOWN")));
        lua_pushstring(context->GetLua(), streamStr.c_str());
        lua_pushstring(context->GetLua(), stream2Str.c_str());
        lua_pushstring(context->GetLua(), shotLimitString.c_str());
        bool preempt = context->getLibScript()->call_on_internal_chain_event_callbacks(InternalEvents::WEAPON_RENDERBOX, 6, 3);
        if (lua_isstring(context->GetLua(), -3)) streamStr = lua_tostring(context->GetLua(), -3);
        if (lua_isstring(context->GetLua(), -2)) stream2Str = lua_tostring(context->GetLua(), -2);
        if (lua_isstring(context->GetLua(), -1)) shotLimitString = lua_tostring(context->GetLua(), -1);
        lua_pop(context->GetLua(), 6);

        if (!preempt)
        {
            int offset = 34;
            if (streamStr.length() > 0)
            {
                freetype::easy_printCenter(51, location.x - (hotKey * 98) + 132, location.y - offset, streamStr);
                offset += 10;
            }
            if (stream2Str.length() > 0)
            {
                freetype::easy_printCenter(51, location.x - (hotKey * 98) + 132, location.y - offset, stream2Str);
                offset += 10;
            }
            if (shotLimitString.length() > 0)
            {
                freetype::easy_printCenter(51, location.x - (hotKey * 98) + 132, location.y - offset, shotLimitString);
            }
        }
    }
}

HOOK_METHOD(WeaponBox, UpdateCooldownBox, (bool forIcon, Point p) -> void)
{
    LOG_HOOK("HOOK_METHOD -> WeaponBox::UpdateCooldownBox -> Begin (CooldownNumbers.cpp)\n")

    float maxHeight;
    int innerInset;
    int outlineExtraHeight;
    int barXOffset;
    float thickness;
    int barWidth;
    int boxWidth;

    if (forIcon)
    {
        barWidth = 2;
        thickness = 1.f;
        outlineExtraHeight = 4;
        barXOffset = 2;
        maxHeight = 22.f;
        innerInset = 1;
        boxWidth = 6;
    }
    else
    {
        barWidth = 4;
        thickness = 2.f;
        outlineExtraHeight = 6;
        barXOffset = 3;
        maxHeight = 33.f;
        innerInset = 2;
        boxWidth = 10;
    }

    // Fix lies the fix; The modifier needs to be clamped if it goes beyond 1
    int newHeight = this->pWeapon->cooldown.second / this->cooldownMax * maxHeight * std::min(this->pWeapon->cooldownModifier, 1.f);
    if (newHeight < 1)
    {
        newHeight = 1;
    }

    if (this->cooldownPoint != p || this->cooldownWidth != boxWidth || this->cooldownHeight != newHeight)
    {
        this->cooldownPoint = p;

        this->cooldownHeight = newHeight;
        this->cooldownWidth = boxWidth;

        int yPos = maxHeight - newHeight;

        for (GL_Primitive* primitive : this->cooldownBox)
        {
            CSurface::GL_DestroyPrimitive(primitive);
        }
        this->cooldownBox.clear();

        this->cooldownBox.emplace_back(CSurface::GL_CreateRectOutlinePrimitive(p.x, p.y + yPos, boxWidth, this->cooldownHeight + outlineExtraHeight, COLOR_WHITE, thickness));

        if (yPos != 0)
        {
            int innerWidth = boxWidth - innerInset;

            if (innerWidth < yPos)
            {
                newHeight = innerWidth;
            }
            else
            {
                newHeight = yPos;
            }

            int x = newHeight + 1;

            Point p1 = Point(1, yPos);
            Point p2 = Point(x, yPos - newHeight);
            Point p3 = Point(x, yPos);

            this->cooldownBox.emplace_back(CSurface::GL_CreateTrianglePrimitive(p1 + p, p2 + p, p3 + p, COLOR_WHITE));

            if (yPos < innerWidth)
            {
                this->cooldownBox.emplace_back(CSurface::GL_CreateRectPrimitive(x + p.x, yPos - newHeight + p.y, innerWidth - newHeight, newHeight, COLOR_WHITE));
            }
        }

        CSurface::GL_DestroyPrimitive(this->cooldownBar);
        this->cooldownBar = CSurface::GL_CreateRectPrimitive(barXOffset + p.x, -this->cooldownHeight, barWidth, this->cooldownHeight, COLOR_WHITE);
    }
}

//HOOK_METHOD(ArtillerySystem, OnLoop, () -> void)
//{
//    super();
//    if (this->GetWeapon() && this->GetWeapon()->blueprint && CustomOptionsManager::GetInstance()->showWeaponCooldown.currentValue)
//    {
//        std::stringstream stream;
//        if (this->GetWeapon()->blueprint->cooldown.first < 0)
//        {
//            stream << G_->GetTextLibrary()->GetText("weapon_cooldown_negative");
//        }
//        else
//        {
//            stream << std::fixed <<std::setprecision(1) << this->GetWeapon()->blueprint->cooldown.first << "/" << this->GetWeapon()->blueprint->cooldown.second;
//        }
//        freetype::easy_printCenter(52, 500, 200, stream.str());
//    }
//}
