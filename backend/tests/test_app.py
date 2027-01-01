from unittest.mock import patch

import pytest

from config import Config

# app.py initializes its database at import time; point that initialization at
# memory so route tests never touch the developer's instance database.
Config.SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
import app as app_module


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module.Config, "STEAM_API_KEY", "test-key")
    app_module.app.config.update(
        TESTING=True,
    )
    return app_module.app.test_client()


def profile_payload():
    return {
        "response": {
            "players": [{
                "steamid": "76561198000000000",
                "personaname": "Test Player",
                "profileurl": "https://steamcommunity.com/id/test-player/",
                "avatar": "avatar.jpg",
                "avatarmedium": "avatar-medium.jpg",
                "avatarfull": "avatar-full.jpg",
            }]
        }
    }


def test_index_renders_search_form(client):
    response = client.get("/")

    assert response.status_code == 200
    assert b'id="steam_id"' in response.data
    assert b"Vanity URL" in response.data


def test_health_check_is_local_and_successful(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


@patch.object(app_module.Config, "STEAM_API_KEY", None)
def test_lookup_reports_missing_server_api_configuration(client):
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 503
    assert b"Steam API access is not configured" in response.data


@patch.object(app_module.Config, "STEAM_API_KEY", "test-key")
def test_lookup_rejects_invalid_numeric_steam_id(client):
    response = client.post("/lookup", data={"steam_id": "12345"})

    assert response.status_code == 200
    assert b"exactly 17 digits" in response.data


def test_lookup_rejects_missing_input(client):
    response = client.post("/lookup", data={})

    assert response.status_code == 200
    assert b"Please provide a valid SteamID" in response.data


@patch.object(app_module.Config, "STEAM_API_KEY", "test-key")
def test_lookup_rejects_excessive_vanity_name(client):
    response = client.post("/lookup", data={"steam_id": "a" * 65})

    assert response.status_code == 200
    assert b"vanity name is too long" in response.data


@patch.object(app_module, "get_owned_games", side_effect=app_module.requests.ConnectionError())
def test_lookup_handles_upstream_network_failure(owned_games, client):
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 502
    assert b"Steam is temporarily unavailable" in response.data


@patch.object(app_module, "get_owned_games")
def test_lookup_handles_rejected_steam_api_key_without_exposing_details(owned_games, client):
    response = app_module.requests.Response()
    response.status_code = 403
    owned_games.side_effect = app_module.requests.HTTPError(
        "upstream detail must not be rendered",
        response=response,
    )

    result = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert result.status_code == 502
    assert b"Steam is temporarily unavailable" in result.data
    assert b"upstream detail" not in result.data


def rendered_total_value(response):
    return response.data.split(b'id="total-value">', 1)[1].split(b"</p>", 1)[0].strip()


@pytest.mark.parametrize("game_prices, expected_total", [
    ({10: 12.99, 20: 0.0}, b"$12.99"),
    ({10: None, 20: None}, b"N/A"),
])
@patch.object(app_module, "get_inventory_values", return_value={})
@patch.object(app_module, "get_achievement_summaries", return_value={})
@patch.object(app_module, "get_game_value_parallel")
@patch.object(app_module, "get_player_summaries", side_effect=lambda steam_id: profile_payload())
@patch.object(app_module, "get_owned_games", return_value={
    "response": {
        "games": [
            {"appid": 10, "name": "Paid Game", "playtime_forever": 120},
            {"appid": 20, "name": "Free Game", "playtime_forever": 0},
        ]
    }
})
def test_lookup_renders_profile_games_and_aggregate_value(
    owned_games, player, prices, achievements, inventories, client, game_prices, expected_total
):
    prices.return_value = game_prices
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 200
    assert b"Test Player" in response.data
    assert b"Paid Game" in response.data
    assert rendered_total_value(response) == expected_total
    prices.assert_called_once_with([10, 20])
    achievements.assert_called_once_with("76561198000000000", [10])


@pytest.mark.parametrize("game_prices, expected_total, expected_coverage", [
    pytest.param(
        {10: 12.99, 20: 0.0, 30: None}, b"$12.99*",
        b"1 priced, 1 free, 1 unavailable", id="mixed",
    ),
    pytest.param(
        {10: 12.99, 20: 0.0, 30: 5.0}, b"$17.99",
        b"2 priced, 1 free, 0 unavailable", id="complete",
    ),
    pytest.param(
        {10: None, 20: 0.0, 30: None}, b"$0.00*",
        b"0 priced, 1 free, 2 unavailable", id="only-free-known",
    ),
    pytest.param(
        {10: None, 20: None, 30: None}, b"N/A",
        b"0 priced, 0 free, 3 unavailable", id="all-unavailable",
    ),
])
@patch.object(app_module, "get_inventory_values", return_value={})
@patch.object(app_module, "get_achievement_summaries", return_value={})
@patch.object(app_module, "get_game_value_parallel")
@patch.object(app_module, "get_player_summaries", side_effect=lambda steam_id: profile_payload())
@patch.object(app_module, "get_owned_games")
def test_lookup_shows_price_coverage(
    owned_games, player, prices, achievements, inventories, client,
    game_prices, expected_total, expected_coverage
):
    owned_games.return_value = {
        "response": {
            "games": [
                {"appid": app_id, "name": f"Game {app_id}", "playtime_forever": 0}
                for app_id in (10, 20, 30)
            ]
        }
    }
    prices.return_value = game_prices
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 200
    assert rendered_total_value(response) == expected_total
    assert expected_coverage in response.data
    assert b"estimated based on current U.S. store prices" in response.data
    # Unavailable prices keep an empty sort value instead of becoming zero.
    unavailable = sum(price is None for price in game_prices.values())
    assert response.data.count(b'data-value=""') == unavailable


@patch.object(app_module, "get_inventory_values", return_value={})
@patch.object(app_module, "get_achievement_summaries", return_value={})
@patch.object(app_module, "get_game_value_parallel", return_value={})
@patch.object(app_module, "get_player_summaries", side_effect=lambda steam_id: profile_payload())
@patch.object(app_module, "get_owned_games", return_value={"response": {"game_count": 0}})
def test_lookup_handles_library_with_no_games(
    owned_games, player, prices, achievements, inventories, client
):
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 200
    assert b"Test Player" in response.data
    assert b'id="total-games">0<' in response.data
    assert b'id="total-hours">0.0<' in response.data
    assert rendered_total_value(response) == b"$0.00"
    assert b'id="price-coverage"' not in response.data


@pytest.mark.parametrize("library", [
    pytest.param({}, id="private"),
    pytest.param({"game_count": 2}, id="missing-games"),
    pytest.param({"game_count": False}, id="invalid-count"),
])
@patch.object(app_module, "get_inventory_values", return_value={})
@patch.object(app_module, "get_achievement_summaries", return_value={})
@patch.object(app_module, "get_game_value_parallel", return_value={})
@patch.object(app_module, "get_player_summaries", return_value=profile_payload())
@patch.object(app_module, "get_owned_games")
def test_lookup_reports_private_or_unavailable_game_details(
    owned_games, player, prices, achievements, inventories, client, library
):
    owned_games.return_value = {"response": library}
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 200
    assert b"Steam game details are private or unavailable" in response.data
    assert b'id="total-games"' not in response.data
    assert b'id="total-value"' not in response.data
    prices.assert_not_called()
    achievements.assert_not_called()
    inventories.assert_not_called()


@pytest.mark.parametrize("summary", [
    pytest.param(None, id="null-payload"),
    pytest.param({}, id="missing-response"),
    pytest.param({"response": None}, id="null-response"),
    pytest.param({"response": {}}, id="missing-players"),
    pytest.param({"response": {"players": []}}, id="empty-players"),
    pytest.param({"response": {"players": "invalid"}}, id="non-list-players"),
    pytest.param({"response": {"players": [None]}}, id="null-player"),
])
@patch.object(app_module, "get_inventory_values")
@patch.object(app_module, "get_achievement_summaries")
@patch.object(app_module, "get_game_value_parallel")
@patch.object(app_module, "get_player_summaries")
@patch.object(app_module, "get_owned_games", return_value={
    "response": {"games": [{"appid": 10, "playtime_forever": 120}]}
})
def test_lookup_reports_unavailable_profile_for_malformed_summary(
    owned_games, player, prices, achievements, inventories, client, summary
):
    player.return_value = summary
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 200
    assert b"Steam profile data is unavailable. Confirm that the profile is public." in response.data
    prices.assert_not_called()
    achievements.assert_not_called()
    inventories.assert_not_called()


@patch.object(app_module, "vanity_url", side_effect=ValueError("Unknown vanity name"))
def test_lookup_shows_vanity_resolution_error(vanity, client):
    response = client.post("/lookup", data={"steam_id": "missing-user"})

    assert response.status_code == 200
    assert b"Unknown vanity name" in response.data


@patch.object(app_module, "get_inventory_values", return_value={})
@patch.object(app_module, "get_achievement_summaries", return_value={})
@patch.object(app_module, "get_game_value_parallel", return_value={})
@patch.object(app_module, "get_owned_games", return_value={"response": {"game_count": 0}})
@patch.object(app_module, "get_player_summaries", side_effect=lambda steam_id: profile_payload())
@patch.object(app_module, "vanity_url", return_value="76561198000000000")
def test_lookup_resolves_vanity_before_fetching_profile(
    vanity, player, owned_games, prices, achievements, inventories, client
):
    response = client.post("/lookup", data={"steam_id": "test-player"})

    assert response.status_code == 200
    vanity.assert_called_once_with("test-player")
    owned_games.assert_called_once_with("76561198000000000")
    player.assert_called_once_with("76561198000000000")


@patch.object(app_module, "get_inventory_values", return_value={})
@patch.object(app_module, "get_achievement_summaries", return_value={})
@patch.object(app_module, "get_game_value_parallel", return_value={})
@patch.object(app_module, "get_owned_games", return_value={"response": {"game_count": 0}})
@patch.object(app_module, "get_player_summaries", side_effect=lambda steam_id: profile_payload())
@patch.object(app_module, "vanity_url")
def test_lookup_uses_numeric_steam_id_without_vanity_resolution(
    vanity, player, owned_games, prices, achievements, inventories, client
):
    response = client.post("/lookup", data={"steam_id": "76561198000000000"})

    assert response.status_code == 200
    vanity.assert_not_called()
    owned_games.assert_called_once_with("76561198000000000")
    player.assert_called_once_with("76561198000000000")
