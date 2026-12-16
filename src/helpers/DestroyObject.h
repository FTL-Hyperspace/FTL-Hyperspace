#pragma once

#include <type_traits>

// Runs the game destructor if object has defined destructor. Returns true, signaling that destructor exists
template <typename T>
auto run_game_destructor_if_exists(T* object, int) -> decltype(object->destructor(), bool())
{
    object->destructor();

    return true;
}

// For structs with no game destructor binding. Runs nothing and returns false,
// signaling that destructor doesn't exist
template <typename T>
bool run_game_destructor_if_exists(T*, long)
{
    return false;
}

// Use to safely remove any FTL struct
// Regression tested in HeapGrowthTest
// 
// Logic:
// Has a vtable -> uses delete.
// Has a game destructor -> runs ->destructor(), then frees the memory with ::operator delete.
// Else -> use delete.
template <typename T>
void destroy_object(T* object)
{
    if (object == nullptr) return;

    if (std::is_polymorphic<T>::value)
    {
        delete object;

        return;
    }

    bool destroyedByGame = run_game_destructor_if_exists(object, 0);

    if (destroyedByGame)
    {   
        // just free the memory as destructor already ran
        ::operator delete(object);

        return;
    }

    delete object;
}
